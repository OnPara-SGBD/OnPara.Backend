"""Bucle reutilitzable per llegir un stream amb un consumer group (RD-02, RNF-05).

Ja existeix: és consume() de workers/_group.py, que fan servir tots els workers
(live, notifier, history i reputation). Aquest fitxer el reexporta perquè es pugui
importar també des d'aquí:

    from common.streams import consume, redis_client

1. Crea el consumer group si no existeix (XGROUP CREATE ... MKSTREAM).
2. Llegeix primer els events pendents d'aquest consumidor (XREADGROUP ... 0),
   que són els que no va arribar a confirmar abans de caure.
3. Després llegeix els nous (XREADGROUP ... >) i, per cadascun, crida la funció
   del worker i el confirma amb XACK.
"""

from workers._group import consume, redis_client

__all__ = ["consume", "redis_client"]
