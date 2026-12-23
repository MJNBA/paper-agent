"""Agent roles.

Until M3 this package hosts a single agent that chains tools (manual §3.1:
do not split before M3). M3 introduces the four-role evidence pipeline:

    Searcher -> Reader -> Synthesizer -> Reviewer

wired in graph.py, with structured artifacts as the only handoff medium.
"""