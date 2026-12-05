"""D3: the architecture registry.

Reads the architectures from config.yaml, says whether each one is live or down,
and gets one ready for a run: ``GET /health``, then ``POST /reset``. A run is
refused if either fails.

``localhost`` is rewritten to ``127.0.0.1``. On Windows it resolves to ``::1``
first, and against a server listening on IPv4 only each new connection then took
about 260 ms (the dispatcher opens one per request). An architecture that listens
on IPv6 only must be written as ``http://[::1]:<port>``.

A mock (``backend.mock_arch``) is only accepted under an entry marked
``mock: true``. Anywhere else it is reported down, so that its echoes are never
shown or recorded under the name of a real architecture.
"""

import asyncio
from collections.abc import Sequence
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit, urlunsplit

import httpx
import yaml
from pydantic import BaseModel, ConfigDict, Field, StrictBool, ValidationError, field_validator

# Real seconds. A refused connection takes about 2 s to be reported on Windows,
# so the health limit is above that to tell it apart from a hung server.
HEALTH_TIMEOUT = 3.0
RESET_TIMEOUT = 30.0  # /reset clears memory and loads seed.sql

# What backend.mock_arch calls itself on /health.
MOCK_HEALTH_NAME = "mock"


class ConfigError(ValueError):
    """config.yaml cannot be used."""


class ArchitectureConfig(BaseModel):
    """One entry under ``architectures`` in config.yaml."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    # Part of the run id, which is a folder name.
    name: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_-]{0,39}$")
    base_url: str
    type: Literal["arch", "baseline"]
    label: str | None = Field(default=None, min_length=1)
    mock: StrictBool = False

    @field_validator("base_url")
    @classmethod
    def _usable_url(cls, value: str) -> str:
        parts = urlsplit(value.strip())
        port = parts.port  # raises ValueError for a port that is not 0-65535
        if parts.scheme not in ("http", "https") or not parts.hostname or port == 0:
            raise ValueError("must be an address such as http://127.0.0.1:8101")
        if parts.username or parts.password or parts.query or parts.fragment:
            raise ValueError("must not carry a user, password, query or fragment")
        netloc = parts.netloc
        if parts.hostname == "localhost":
            netloc = "127.0.0.1" if port is None else f"127.0.0.1:{port}"
        return urlunsplit((parts.scheme, netloc, parts.path.rstrip("/"), "", ""))

    @property
    def display_label(self) -> str:
        label = self.label or self.name
        if self.mock and "mock" not in label.lower():
            return f"{label} (mock)"
        return label


def parse_architectures(config: object) -> list[ArchitectureConfig]:
    """The validated ``architectures`` list of a parsed config.yaml."""
    entries = config.get("architectures") if isinstance(config, dict) else None
    if not isinstance(entries, list) or not entries:
        raise ConfigError("'architectures' must be a list with at least one entry")
    architectures: list[ArchitectureConfig] = []
    for number, entry in enumerate(entries, start=1):
        try:
            architectures.append(ArchitectureConfig.model_validate(entry))
        except ValidationError as error:
            problems = "; ".join(
                f"{'.'.join(str(part) for part in e['loc']) or 'entry'}: {e['msg']}"
                for e in error.errors()
            )
            raise ConfigError(f"architecture {number}: {problems}") from error
    for field in ("name", "base_url"):
        seen: set[str] = set()
        for architecture in architectures:
            # Names are compared without case: run folders are, on Windows.
            value = getattr(architecture, field).lower()
            if value in seen:
                raise ConfigError(
                    f"two architectures have the {field} {getattr(architecture, field)!r}"
                )
            seen.add(value)
    return architectures


def load_architectures(path: Path) -> list[ArchitectureConfig]:
    try:
        config = yaml.safe_load(path.read_text(encoding="utf-8"))
        return parse_architectures(config)
    except (OSError, yaml.YAMLError, ConfigError) as error:
        raise ConfigError(f"{path}: {error}") from error


@dataclass(frozen=True)
class Target:
    """An architecture a run can be started against."""

    name: str
    label: str
    base_url: str
    type: str = "arch"
    mock: bool = False


@dataclass(frozen=True)
class Health:
    state: Literal["live", "down"]
    detail: str | None = None  # why it is down
    reported_name: str | None = None  # from /health
    version: str | None = None


class Refused(Exception):
    """The architecture is not ready for a run; the message says why."""


def _down(detail: str) -> Health:
    return Health("down", detail)


class Registry:
    def __init__(
        self,
        architectures: Sequence[ArchitectureConfig],
        health_timeout: float = HEALTH_TIMEOUT,
        reset_timeout: float = RESET_TIMEOUT,
    ) -> None:
        self.architectures = list(architectures)
        self.health_timeout = health_timeout
        self.reset_timeout = reset_timeout
        self._checking: asyncio.Task | None = None
        # One client for the life of the app, made before any run: building one
        # blocks the event loop long enough to make a send late.
        self._client: httpx.AsyncClient | None = self._new_client()

    @classmethod
    def from_file(cls, path: Path, **options) -> "Registry":
        return cls(load_architectures(path), **options)

    def targets(self) -> list[Target]:
        """In config order."""
        return [
            Target(a.name, a.display_label, a.base_url, a.type, a.mock) for a in self.architectures
        ]

    async def check(self, target: Target) -> Health:
        """Ask ``/health`` now. Never raises for anything the architecture does."""
        try:
            async with asyncio.timeout(self.health_timeout):
                response = await self._http().get(f"{target.base_url}/health")
        except TimeoutError:
            return _down(f"no answer from /health within {self.health_timeout:g} s")
        except httpx.ConnectError:
            return _down("cannot connect")
        except Exception as error:
            return _down(f"/health failed: {type(error).__name__}")
        if response.status_code != 200:
            return _down(f"/health answered HTTP {response.status_code}")
        try:
            body = response.json()
        except ValueError:
            return _down("/health did not answer with JSON")
        if not isinstance(body, dict) or not all(
            isinstance(body.get(key), str) and body[key] for key in ("name", "version")
        ):
            return _down("/health did not give a name and a version")
        reported, version = body["name"], body["version"]
        if body.get("ready") is not True:
            return Health("down", "/health says it is not ready", reported, version)
        if reported == MOCK_HEALTH_NAME and not target.mock:
            return Health(
                "down",
                "mock here, entry not marked mock",
                reported,
                version,
            )
        return Health("live", None, reported, version)

    async def statuses(self, fresh: bool = False) -> list[dict]:
        """Every architecture with its state, checked side by side.

        Callers that overlap share one round of checks. With ``fresh``, a round
        that was already under way is not enough: it is waited out, and the
        answer comes from one begun after this call.
        """
        if fresh and (earlier := self._checking) is not None:
            await asyncio.wait([earlier])  # does not cancel it if this caller is
            if earlier.cancelled():  # by aclose: start nothing on a closed registry
                raise asyncio.CancelledError
        # After that wait, a round still running was begun by another caller since.
        if self._checking is None or self._checking.done():
            self._checking = asyncio.create_task(self._check_all())
        return await asyncio.shield(self._checking)

    async def prepare(self, target: Target, run_id: str) -> Health:
        """Health check, then reset. Raises ``Refused`` if either fails."""
        health = await self.check(target)
        if health.state != "live":
            raise Refused(f"{target.label} at {target.base_url} is down: {health.detail}")
        failed = f"{target.label} at {target.base_url} could not be reset"
        try:
            async with asyncio.timeout(self.reset_timeout):
                response = await self._http().post(
                    f"{target.base_url}/reset", json={"run_id": run_id}
                )
        except TimeoutError:
            raise Refused(f"{failed}: no answer within {self.reset_timeout:g} s") from None
        except Exception as error:
            raise Refused(f"{failed}: {type(error).__name__}") from error
        if response.status_code != 200:
            raise Refused(f"{failed}: HTTP {response.status_code}")
        try:
            body = response.json()
        except ValueError:
            body = None
        if not isinstance(body, dict) or body.get("ok") is not True:
            raise Refused(f'{failed}: the answer was not {{"ok": true}}')
        return health

    async def aclose(self) -> None:
        checking, self._checking = self._checking, None
        if checking is not None and not checking.done():
            checking.cancel()
            await asyncio.gather(checking, return_exceptions=True)
        client, self._client = self._client, None
        if client is not None:
            await client.aclose()

    # -- internals -------------------------------------------------------

    async def _check_all(self) -> list[dict]:
        targets = self.targets()
        results = await asyncio.gather(*(self.check(target) for target in targets))
        return [{**asdict(target), **asdict(health)} for target, health in zip(targets, results)]

    def _new_client(self) -> httpx.AsyncClient:
        # Each request has its own overall deadline. No reuse, as in the
        # dispatcher: a pooled connection can be closed under the next request.
        return httpx.AsyncClient(
            timeout=None,
            limits=httpx.Limits(max_connections=None, max_keepalive_connections=0),
            trust_env=False,
        )

    def _http(self) -> httpx.AsyncClient:
        if self._client is None:  # the app was started again after a shutdown
            self._client = self._new_client()
        return self._client
