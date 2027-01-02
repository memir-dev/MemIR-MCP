"""Python control-flow & import parity corpus."""

if True:
    def branch_if(x):
        return x + 1
elif False:
    def branch_elif(x):
        return x + 2
else:
    def branch_else(x):
        return x + 3

try:
    def try_body():
        return 1
except RuntimeError:
    def except_body():
        return 2
finally:
    def finally_body():
        return 3


class CoreEngine:
    def compute(self, n):
        return branch_if(n)
