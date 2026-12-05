-- =====================================================================
-- OnPara · esquema de PostgreSQL
--
-- Postgres l'executa sol el primer cop que s'engega amb el volum buit.
-- Si el modifiques, perquè s'apliqui cal esborrar les dades:
--     docker compose down -v && docker compose up
--
-- Regla de repartiment: el que ha de durar i necessita integritat va aquí;
-- el que caduca en hores o s'ha de servir en mil·lisegons va a Redis
-- (vegeu db/redis/KEYS.md).
-- =====================================================================

CREATE EXTENSION IF NOT EXISTS pg_trgm;   -- cerca aproximada d'estacions (RF-04, RT-05)
CREATE EXTENSION IF NOT EXISTS unaccent;  -- cercar sense accents ("Sant Celoni" = "sant celoni")


-- ---------------------------------------------------------------------
-- 1. Horari oficial de Renfe (GTFS estàtic) · RD-09
--    Ho omple ingest/load_gtfs.py
-- ---------------------------------------------------------------------

CREATE TABLE stations (
    stop_id         text PRIMARY KEY,
    name            text NOT NULL,
    lat             double precision NOT NULL,
    lon             double precision NOT NULL,
    parent_station  text                      -- estació "mare" si n'hi ha (GTFS)
);
CREATE INDEX stations_name_trgm ON stations USING gin (name gin_trgm_ops);

CREATE TABLE routes (
    route_id    text PRIMARY KEY,
    short_name  text NOT NULL,                -- "R11"
    long_name   text,                         -- "Barcelona - Girona - Portbou"
    color       text,                         -- color oficial de la línia, sense #
    text_color  text
);

-- Quins dies funciona cada servei
CREATE TABLE calendar (
    service_id  text PRIMARY KEY,
    monday      boolean NOT NULL,
    tuesday     boolean NOT NULL,
    wednesday   boolean NOT NULL,
    thursday    boolean NOT NULL,
    friday      boolean NOT NULL,
    saturday    boolean NOT NULL,
    sunday      boolean NOT NULL,
    start_date  date NOT NULL,
    end_date    date NOT NULL
);

-- Excepcions al calendari (festius, obres...)
CREATE TABLE calendar_dates (
    service_id      text NOT NULL,
    date            date NOT NULL,
    exception_type  smallint NOT NULL CHECK (exception_type IN (1, 2)),  -- 1 = afegit, 2 = suprimit
    PRIMARY KEY (service_id, date)
);

CREATE TABLE trips (
    trip_id       text PRIMARY KEY,
    route_id      text NOT NULL REFERENCES routes (route_id),
    service_id    text NOT NULL,              -- pot ser només a calendar_dates, per això no és FK
    headsign      text,                       -- destinació que mostra el tren
    direction_id  smallint,
    shape_id      text
);
CREATE INDEX trips_route_idx ON trips (route_id);

-- Les hores són interval i no time perquè GTFS permet hores > 24:00
-- (un tren que surt a les 23:50 i arriba a les 00:30 té "24:30:00").
CREATE TABLE stop_times (
    trip_id         text NOT NULL REFERENCES trips (trip_id) ON DELETE CASCADE,
    stop_sequence   integer NOT NULL,
    stop_id         text NOT NULL REFERENCES stations (stop_id),
    arrival_time    interval NOT NULL,
    departure_time  interval NOT NULL,
    PRIMARY KEY (trip_id, stop_sequence)
);
CREATE INDEX stop_times_stop_idx ON stop_times (stop_id, departure_time);

-- Recorregut de cada línia, per dibuixar-la al mapa
CREATE TABLE shapes (
    shape_id     text NOT NULL,
    pt_sequence  integer NOT NULL,
    lat          double precision NOT NULL,
    lon          double precision NOT NULL,
    PRIMARY KEY (shape_id, pt_sequence)
);

-- Històric de retards per tren, dia i parada (RF-37, RD-12).
-- El document d'estructura proposa fer l'anàlisi amb Redis Time Series;
-- aquesta taula queda com a còpia durable o alternativa si l'equip ho decideix.
CREATE TABLE stop_delays (
    trip_id        text NOT NULL,
    service_date   date NOT NULL,
    stop_id        text NOT NULL,
    delay_seconds  integer NOT NULL,
    recorded_at    timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (trip_id, service_date, stop_id)
);


-- ---------------------------------------------------------------------
-- 2. Usuaris i activitat dels viatgers · RD-10, RD-11
--    trip_id no és clau forana de trips a propòsit: en recarregar l'horari
--    de Renfe no volem esborrar l'historial dels usuaris.
-- ---------------------------------------------------------------------

-- El username és l'àlies públic (RNF-12): no guardem ni correu ni nom real.
CREATE TABLE users (
    id             bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    username       text NOT NULL CHECK (char_length(username) BETWEEN 3 AND 30),
    password_hash  text,                      -- Argon2 (RNF-09), mai la contrasenya; NULL si entra amb Google
    google_sub     text UNIQUE,               -- identificador de Google (no és el correu); NULL si no fa servir Google
    role           text NOT NULL DEFAULT 'viatger' CHECK (role IN ('viatger', 'admin')),
    blocked        boolean NOT NULL DEFAULT false,   -- RF-41
    created_at     timestamptz NOT NULL DEFAULT now()
);
CREATE UNIQUE INDEX users_username_lower_idx ON users (lower(username));

-- Trajectes guardats a la cartera (RF-06). No és un bitllet de transport.
CREATE TABLE tickets (
    id                   bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    user_id              bigint NOT NULL REFERENCES users (id) ON DELETE CASCADE,
    trip_id              text NOT NULL,
    service_date         date NOT NULL,
    origin_stop_id       text NOT NULL REFERENCES stations (stop_id),
    destination_stop_id  text NOT NULL REFERENCES stations (stop_id),
    source               text NOT NULL DEFAULT 'manual' CHECK (source IN ('manual', 'ocr')),
    created_at           timestamptz NOT NULL DEFAULT now()
    -- únic per tram (tickets_user_trip_stretch_key, més avall amb els habituals)
);

-- Trajectes habituals (bloc 2, RF-07): "Girona -> Sants, de dilluns a divendres, el de les 08:05"
CREATE TABLE IF NOT EXISTS habituals (
    id                   bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    user_id              bigint NOT NULL REFERENCES users (id) ON DELETE CASCADE,
    origin_stop_id       text NOT NULL REFERENCES stations (stop_id),
    destination_stop_id  text NOT NULL REFERENCES stations (stop_id),
    departure            time NOT NULL,             -- hora de sortida de l'origen
    weekdays             smallint[] NOT NULL CHECK (cardinality(weekdays) BETWEEN 1 AND 7),  -- 0 dilluns ... 6 diumenge
    remind_min           smallint NOT NULL DEFAULT 15 CHECK (remind_min BETWEEN 0 AND 120),  -- avís, minuts abans
    created_at           timestamptz NOT NULL DEFAULT now(),
    UNIQUE (user_id, origin_stop_id, destination_stop_id, departure)
);

-- Quins dies ja s'ha posat a la cartera el tren d'un habitual. Així, si l'usuari el treu, no torna
CREATE TABLE IF NOT EXISTS habitual_days (
    habitual_id   bigint NOT NULL REFERENCES habituals (id) ON DELETE CASCADE,
    service_date  date NOT NULL,
    PRIMARY KEY (habitual_id, service_date)
);

ALTER TABLE tickets ADD COLUMN IF NOT EXISTS habitual_id bigint REFERENCES habituals (id) ON DELETE SET NULL;
-- Un mateix tren es pot guardar més d'un cop el mateix dia si és amb un altre tram (Girona -> Figueres i
-- Flaçà -> Figueres): no es pot repetir el mateix tren, dia, origen i destinació
ALTER TABLE tickets DROP CONSTRAINT IF EXISTS tickets_user_id_trip_id_service_date_key;
CREATE UNIQUE INDEX IF NOT EXISTS tickets_user_trip_stretch_key
    ON tickets (user_id, trip_id, service_date, origin_stop_id, destination_stop_id);

-- "He pujat" (RF-16); gps_verified si era a menys de 200 m del tren (RF-17)
CREATE TABLE checkins (
    id            bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    user_id       bigint NOT NULL REFERENCES users (id) ON DELETE CASCADE,
    trip_id       text NOT NULL,
    service_date  date NOT NULL,
    gps_verified  boolean NOT NULL DEFAULT false,
    created_at    timestamptz NOT NULL DEFAULT now(),
    UNIQUE (user_id, trip_id, service_date)
);

-- Historial de reports (RF-18 a RF-22). Els reports "en directe" són a Redis.
CREATE TABLE reports (
    id                  bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    user_id             bigint NOT NULL REFERENCES users (id) ON DELETE CASCADE,
    trip_id             text NOT NULL,
    service_date        date NOT NULL,
    category            text NOT NULL CHECK (category IN
                          ('puntual', 'retard', 'ple', 'aturat', 'sense_clima', 'incidencia', 'cancellat')),
    observed_delay_min  smallint CHECK (observed_delay_min BETWEEN 0 AND 600),   -- RF-19
    comment             varchar(140),                                            -- RF-19, RNF-10
    gps_verified        boolean NOT NULL DEFAULT false,                          -- RF-26
    status              text NOT NULL DEFAULT 'per_confirmar' CHECK (status IN
                          ('per_confirmar', 'fiable', 'descartat', 'eliminat')), -- RF-27, RF-41
    created_at          timestamptz NOT NULL DEFAULT now(),
    expires_at          timestamptz NOT NULL                                     -- RF-21
);
CREATE INDEX reports_trip_idx ON reports (trip_id, service_date);
CREATE INDEX reports_user_idx ON reports (user_id, created_at DESC);

-- Confirmar (+1) o desmentir (-1) un report d'un altre viatger (RF-20)
CREATE TABLE report_votes (
    report_id   bigint NOT NULL REFERENCES reports (id) ON DELETE CASCADE,
    user_id     bigint NOT NULL REFERENCES users (id) ON DELETE CASCADE,
    vote        smallint NOT NULL CHECK (vote IN (-1, 1)),
    created_at  timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (report_id, user_id)
);

-- Cada punt de reputació amb el seu motiu, per poder-ho auditar (RD-11, RF-28).
-- Reputació (RF-23) = (encerts + 1) / (reports avaluats + 2); un usuari nou té 0,5.
CREATE TABLE reputation_events (
    id          bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    user_id     bigint NOT NULL REFERENCES users (id) ON DELETE CASCADE,
    report_id   bigint REFERENCES reports (id) ON DELETE SET NULL,
    delta       smallint NOT NULL,            -- +1 encert, -1 error
    reason      text NOT NULL,                -- "Renfe ha confirmat el teu retard"
    created_at  timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX reputation_events_user_idx ON reputation_events (user_id, created_at DESC);
