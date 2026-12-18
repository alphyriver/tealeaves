-- Telegram Desktop HTML exports are a fourth import source (importers/telegram_html.py).
ALTER TABLE imports DROP CONSTRAINT imports_source_check;
ALTER TABLE imports ADD CONSTRAINT imports_source_check
    CHECK (source IN ('api', 'desktop_json', 'desktop_html', 'backup'));
