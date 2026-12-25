-- A finding can be retired with nothing newer to replace it: a rerun that found no open loops, or a person with
-- no conversations left to read (#238). Its superseded_by then holds its own id, so every reader that shows only
-- current rows ("superseded_by IS NULL", the Grafana views included) stops showing it without a change.
COMMENT ON COLUMN findings.superseded_by IS
    'The finding that replaced this one, or its own id when it was retired with nothing newer (#238). NULL: current.';
