# Schemas (ships with the platform)

The per-pathogen TSV column schemas (`cholera.json`, `ecoli.json`,
`klebsiella.json`, `malariaHuman.json`, `malariaVector.json`, `mpox.json`,
`sarscov.json`).

**Origin:** `agari-datagen/schemas/` is where they are edited; the durable
copy lives in `agari-stack/schemas/`. This directory is the runtime copy baked
into the platform image so `manage.py load_system` — run by the Helm migrate
Job and Compose's migrate service right after `migrate` — can seed pathogens
and schemas with no external input. Every environment that runs the deploy path
is therefore a complete system by construction.

To refresh after the source copies change:

```sh
cp ../agari-stack/schemas/*.json schemas/   # from the workspace root
```

Keep the copies byte-identical (`diff -rq ../agari-stack/schemas schemas`);
`load_system` rewrites the stored schema whenever this copy differs from the
database, so a drift here changes what every deployment validates uploads
against.
