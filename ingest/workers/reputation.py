"""Worker de reputació (pendent d'implementar · bloc 4).

Contrasta els reports de retard amb el feed oficial uns minuts després i
suma o resta punts (RF-24). Reputació = (encerts + 1) / (reports avaluats + 2).
Desa cada moviment a reputation_events (PostgreSQL) i el valor a rep:ranking (Redis).
"""
