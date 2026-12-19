-- Daily mood check-in (#51): a valence slider and the international PANAS short form (Thompson 2007),
-- one row per day. Kept only here: not sent out, not in MCP, not readable by the Grafana role.
CREATE TABLE mood_entries (
    day         date PRIMARY KEY,
    valence     smallint NOT NULL CHECK (valence BETWEEN 0 AND 100),  -- 0 very bad, 100 very good
    -- I-PANAS-SF items, "today", 1 (not at all) to 5 (extremely)
    upset       smallint NOT NULL CHECK (upset BETWEEN 1 AND 5),
    hostile     smallint NOT NULL CHECK (hostile BETWEEN 1 AND 5),
    alert       smallint NOT NULL CHECK (alert BETWEEN 1 AND 5),
    ashamed     smallint NOT NULL CHECK (ashamed BETWEEN 1 AND 5),
    inspired    smallint NOT NULL CHECK (inspired BETWEEN 1 AND 5),
    nervous     smallint NOT NULL CHECK (nervous BETWEEN 1 AND 5),
    determined  smallint NOT NULL CHECK (determined BETWEEN 1 AND 5),
    attentive   smallint NOT NULL CHECK (attentive BETWEEN 1 AND 5),
    afraid      smallint NOT NULL CHECK (afraid BETWEEN 1 AND 5),
    active      smallint NOT NULL CHECK (active BETWEEN 1 AND 5),
    note        text,
    created_at  timestamptz NOT NULL DEFAULT now(),
    updated_at  timestamptz NOT NULL DEFAULT now()
);
REVOKE ALL ON mood_entries FROM grafana_ro;
