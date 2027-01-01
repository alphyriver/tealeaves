-- The privacy level that a text left on, or waits on (#595): 1 is Careful, 2 is My own decision. None is a row from before, when
-- every install was careful, or one without text from your conversations.
ALTER TABLE outbound_log ADD COLUMN level smallint;
ALTER TABLE outbound_pending ADD COLUMN level smallint;
-- When this session's user last proved to the sign-in provider who they are, for what asks for that again.
ALTER TABLE auth_sessions ADD COLUMN confirmed_at timestamptz;
