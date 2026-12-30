"""Agent Mode (book §20): tool registry, planner, executor and output formatter.

Answering is fixed application logic; in Agent Mode an AI agent chooses and sequences
permitted steps toward a goal. Every element the book names as test evidence — the
plan before execution, each tool call with arguments and result class, every
authorisation decision, the stop reason — is a first-class record in the run.
"""
