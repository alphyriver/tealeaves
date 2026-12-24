-- A descriptive metric can be checked for stability (#38): whether it ranks people alike in the earlier and later
-- halves of each history (style matching). Two statuses for it, beside the comparisons with Claude.
ALTER TABLE metric_status DROP CONSTRAINT metric_status_status_check;
ALTER TABLE metric_status ADD CONSTRAINT metric_status_status_check
    CHECK (status IN ('descriptive', 'unchecked', 'agree', 'disagree', 'stable', 'unstable'));
