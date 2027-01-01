# Handroom static site

Build a static site bundle from the dashboard report Parquet files:

```bash
venv/bin/python -m pipelines.static_dashboard \
  --reports data/04_reporting \
  --output dist
```

The output directory (`dist/`) is ready to publish with a static hosting
provider. Make sure the report files are available in the build environment:
the generated Parquet data is intentionally not committed to Git.

To build a bundle from the sample reports:

```bash
venv/bin/python -m pipelines.static_dashboard \
  --reports data/04_reporting/sample \
  --output dist
```

For local preview, serve the generated directory over HTTP:

```bash
python -m http.server --directory dist 8000
```

The bundle contains the HTML, JavaScript, CSS, tile artwork and attribution,
`data/stats.json`, a `data/manifest.json`, and compressed JSON chunks named
`data/hands-00000.json.gz`, etc. The browser requests only the chunk that
contains the selected hand and keeps a small number of nearby chunks cached.
Chunk size defaults to 10,000 winning hands and can be changed with
`--chunk-size`.

The static bundle does not need `dashboard/server.py` or a database. It is
publicly accessible, so publish only report data that you are comfortable
making available to anyone. The full report contains millions of winning
hands and produces a large set of data chunks; check the target host's asset,
storage, and bandwidth limits before deploying the full dataset.

The source dashboard remains in API mode for local browsing with
`venv/bin/python -m dashboard.server`. The static build switches the bundle to
static-data mode and does not make API requests.
