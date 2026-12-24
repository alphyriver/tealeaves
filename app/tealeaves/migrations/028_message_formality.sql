-- Formality from a classifier model (#18): the model's probability that a message is formal, set on English
-- messages only, when analysis.classifier.formality_model is set. Nullable, so adding it rewrites no rows; the
-- scores arrive with the next `tealeaves rescore`.
ALTER TABLE message_scores ADD COLUMN formality real;
