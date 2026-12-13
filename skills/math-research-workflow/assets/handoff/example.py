"""Finite observations only. Run with Python 3, no third-party packages."""
from math import fsum, sqrt

print("n,A,E,A/E")
for N in (10, 100, 1000, 10000):
	X = [1 / sqrt(J) for J in range(1, N + 1)] + [0.0]
	A = fsum(V * V for V in X)
	E = fsum((J * (U - V)) ** 2 for J, (U, V) in enumerate(zip(X, X[1:]), 1))
	print(f"{N},{A:.9f},{E:.9f},{A/E:.9f}")
