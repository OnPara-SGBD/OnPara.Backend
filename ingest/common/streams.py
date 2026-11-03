"""Bucle reutilitzable per llegir un stream amb un consumer group.

Pendent d'implementar. La idea és que tots els workers el facin servir:

1. Crear el consumer group si no existeix (XGROUP CREATE ... MKSTREAM).
2. Llegir primer els events pendents d'aquest consumidor (XREADGROUP ... 0),
   que són els que no va arribar a confirmar abans de caure (RNF-05).
3. Llegir els events nous (XREADGROUP ... >) i, per cadascun, cridar la funció
   del worker i confirmar-lo amb XACK.
