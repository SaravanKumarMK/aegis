"""The testbed agent: the only process that touches the Docker socket.

It exposes fixed, signed actions over HTTP (docs/rebuild/DESIGN.md sections 3
and 4) and holds the breaker and its vault, so the record of what was broken
never leaves the laptop.
"""
