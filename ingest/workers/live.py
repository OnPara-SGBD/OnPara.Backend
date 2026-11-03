"""Worker d'estat en directe (pendent d'implementar · persona 1).

Llegeix stream:feed i manté l'estat actual de cada tren:
- train:{trip_id} (Hash + TTL): retard, propera parada, cancel·lat (RD-03).
- trains:geo (GEO): posició de cada tren per al mapa (RD-04).
"""
