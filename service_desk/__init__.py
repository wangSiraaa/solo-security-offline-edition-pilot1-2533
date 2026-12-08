"""On-site service desk / arrival console for the reading-room route basis.

The reader side (``reading_room.basis``) publishes a versioned, checksummed
*route basis* describing what the actual delivered map supports.  This package
is the independent operating side at the simulated entrance:

* :mod:`service_desk.world`   deterministic simulated venue maps + duty data,
* :mod:`service_desk.model`    tickets, closures, aids, shifts, activations,
* :mod:`service_desk.store`    append-event + JSON-snapshot registry (the live
                              roster -- never just a printed list),
* :mod:`service_desk.console` the console that consumes a basis, holds closure
                              notices / duty aids / review authority, and
                              really activates segments or opens a valid
                              waiting-for-escort ticket,
* :mod:`service_desk.policy`  the two step-free handling methods for a closure
                              arriving after a visitor departed:
                              segmented activation vs walk-through whole
                              arrangement,
* :mod:`service_desk.passes`  the usable pass handed over at the entrance.

Pure standard library; the console only depends on the basis contract and the
``reading_room.routing`` planning kernel -- it never opens the sealed edition or
the network.
"""

__version__ = "0.1.0"
