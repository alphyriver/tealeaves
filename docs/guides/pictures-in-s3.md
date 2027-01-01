# Profile pictures in S3

Profile pictures are kept in the database unless you choose an S3-compatible bucket. Most installs don't need this. With
`storage.photos: s3` (config.yaml, with `storage.s3.endpoint` and `bucket`, and the keys `S3_ACCESS_KEY` and `S3_SECRET_KEY`), they
go to an S3-compatible bucket instead. These can also be set in the server's environment (`TEALEAVES__STORAGE__PHOTOS=s3` and so on,
[settings](../install/settings.md#settings)). While S3 is asked for but any of the four is missing, pictures pause: none is fetched
or shown, so pages show initials, and none is deleted, so a key file missing for a moment doesn't empty the bucket. Status says what
is missing.

- **What S3 sees:** an encrypted blob for each picture (Fernet: AES-128 with an HMAC), its size, and when it was written, read and
    deleted. Each picture has a key of its own, made when it is uploaded and kept only in its row in the database. Each object has a
    random name. The bucket holds nothing readable, and nothing that says whose a picture is.
- **Who talks to S3:** the importer uploads pictures and deletes them, and the web app reads them. Your browser never does: the
    picture still comes from tealeaves' own address, after sign-in, with no link to the bucket. Nothing else in tealeaves has the S3
    keys.
- **Forget and the other deletes still hold.** Deleting a picture deletes its row, and with it the only copy of its key, so the
    object can't be read from that moment, even if S3 is down or the bucket keeps old versions. The object itself is queued for
    deletion and tried every minute or so, less often after each failure, until S3 confirms it. Status shows how many are waiting.
    An upload is queued for deletion before it starts and taken off the queue once it is written down, so a stop in between leaves
    nothing behind.
- **If the bucket loses a picture:** the web app notices when a page asks for it. It deletes the picture's row, the person gets
    their initials, and the next pull fetches the picture from Telegram again and uploads it with a new key under a new name. The
    same goes for one that doesn't open with its key. Only S3 saying that the object doesn't exist counts: while S3 can't be reached
    or answers with an error, every picture is kept. AWS says so only to a key that may also list the bucket (`s3:ListBucket`);
    without that it answers 403, and the picture stays missing.
- **Changing where they go:** setting `storage.photos` to the other place deletes the pictures kept in the old one within a minute
    (those in S3 are queued for deletion), and the next pull fetches them into the new one.
- **Backups:** the nightly backup holds the keys, not the pictures. Restoring it without the bucket's objects gives initials, and
    each picture is fetched again by the first pull after a page asked for it. Turn the bucket's versioning off, or old encrypted
    copies stay until the bucket expires them.

**Next:** [what is kept on your server](../reference/what-is-kept.md), or [every setting](../reference/settings.md).
