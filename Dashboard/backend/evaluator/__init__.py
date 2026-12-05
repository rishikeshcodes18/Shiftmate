"""D7: the evaluator, run after the simulation ends.

The only part of the dashboard that reads the answer key (``loader``). ``judge``
asks the judge model, ``metrics`` computes the figures, ``report`` and ``audit``
write them into the run folder, ``runner`` ties them together, and
``python -m backend.evaluator`` runs it from the command line.
"""
