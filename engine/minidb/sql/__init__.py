"""The SQL layer of minidb (Chapter 8): parser.py turns the text into an AST (ast.py), binder.py resolves its
names against the catalog, planner.py turns the bound query into a tree of operators (operators.py), and expr.py
computes the values.

Inputs: the statements of the subset that parser.py describes, with the values of expr.py (INTEGER, REAL, TEXT and
NULL, and the parameters bound to them); grammatical SQL outside the subset raises NotSupported in the parser,
before the other modules see it, except a function that expr.py does not have, which expr.py refuses.
"""
