-- Your own ratings (#54): closeness to a person (Inclusion of Other in the Self, Aron et al. 1992, one item 1-7)
-- and how you see them (Ten-Item Personality Inventory, Gosling et al. 2003, ten items 1-7); #162 adds the
-- IPIP-NEO-120 for yourself. A row per rating, so earlier ratings stay. Kept only here: not sent out, not in MCP,
-- not readable by the Grafana role; Forget deletes a person's rows, and merging people moves them.
CREATE TABLE ratings (
    id          bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    person_id   bigint NOT NULL REFERENCES persons(id) ON DELETE CASCADE,
    instrument  text NOT NULL CHECK (instrument IN ('ios', 'tipi', 'ipip_neo_120')),
    items       smallint[] NOT NULL,           -- the answers in the instrument's own order
    created_at  timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX ratings_person ON ratings (person_id, instrument, created_at DESC);
REVOKE ALL ON ratings FROM grafana_ro;
