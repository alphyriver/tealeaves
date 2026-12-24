-- Sign-in from the deploy config (#190): a read-only 'user' access level, and whether an account's access came from
-- its groups in the provider (worked out again at every sign-in) or from an admin's choice.
ALTER TABLE accounts DROP CONSTRAINT accounts_access_check;
ALTER TABLE accounts ADD CONSTRAINT accounts_access_check
    CHECK (access IN ('waiting', 'admin', 'user', 'turned_away'));
ALTER TABLE accounts ADD COLUMN from_groups boolean NOT NULL DEFAULT false;
