-- Settings nothing reads any more (#43): drop the rows the settings table mirrored from config.yaml or the page.
DELETE FROM settings
 WHERE key IN ('anonymiser.places_level', 'mcp.text_tools',
               'import.platforms.telegram.enabled', 'import.platforms.telegram.route')
    OR key LIKE 'import.platforms.whatsapp.%'
    OR key LIKE 'import.platforms.instagram.%';
