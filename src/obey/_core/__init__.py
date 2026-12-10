"""Sans-IO protocol core.

Pure functions and state machines over bytes and values. Nothing here starts a
process, opens a socket, reads a clock or starts a thread. The sync and async
transports call the same functions in the same order.
"""
