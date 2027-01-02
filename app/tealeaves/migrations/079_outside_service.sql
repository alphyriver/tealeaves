-- The key for an outside model can be for another service too, at an address that the admin typed (#8). The address is inside key_enc.
ALTER TABLE outside_key DROP CONSTRAINT outside_key_provider_check;
ALTER TABLE outside_key ADD CONSTRAINT outside_key_provider_check CHECK (provider IN ('anthropic', 'openai', 'service'));
