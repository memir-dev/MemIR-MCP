import py_pkg.core as core_mod
from py_pkg.core import CoreEngine as CE, branch_else


def run_consumer(n):
    eng = CE()
    return eng.compute(n) + branch_else(n) + core_mod.branch_if(n)
