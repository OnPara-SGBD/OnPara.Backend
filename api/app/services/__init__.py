"""Lògica de negoci de l'API: matching de trens, reputació, previsió de retards.

Els routers criden els serveis, i els serveis criden els repositoris
(redis_repo.py i pg_repo.py). Així cap router parla directament amb les bases.
"""
