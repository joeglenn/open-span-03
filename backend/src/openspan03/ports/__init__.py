"""Ports: every external thing the engine talks to, as a typing.Protocol (plan 2.14).

Adapters in openspan03.adapters implement them; each port has an in-memory fake and a
shared contract suite in tests/contract/suites that both the fake and the real adapter pass.
"""
