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

## Publish a sample demo to GitHub Pages

The workflow needs its report inputs in the repository. The three required
sample reports are already in `data/04_reporting/sample/` and total about
0.6 MB. `.gitignore` allows only these three files from `data/`; the full
reports, primary tables, raw database, and `tile_change_summary.parquet` remain
ignored. These reports contain the sample dashboard data, so only publish them
if you are comfortable making that data public.

1. Add `.github/workflows/deploy-pages.yml` with this workflow:

   ```yaml
   name: Deploy sample dashboard

   on:
     push:
       branches: [release]
     workflow_dispatch:

   permissions:
     contents: read
     pages: write
     id-token: write

   concurrency:
     group: github-pages
     cancel-in-progress: true

   jobs:
     build:
       runs-on: ubuntu-latest
       steps:
         - uses: actions/checkout@v6
         - uses: actions/setup-python@v6
           with:
             python-version: "3.11"
         - name: Install dependencies
           run: python -m pip install -r requirements.txt
         - uses: actions/configure-pages@v5
         - name: Build sample site
           run: >-
             python -m pipelines.static_dashboard
             --reports data/04_reporting/sample
             --output dist
             --chunk-size 2000
         - uses: actions/upload-pages-artifact@v4
           with:
             path: dist

     deploy:
       environment:
         name: github-pages
         url: ${{ steps.deployment.outputs.page_url }}
       runs-on: ubuntu-latest
       needs: build
       permissions:
         pages: write
         id-token: write
       steps:
         - name: Deploy to GitHub Pages
           id: deployment
           uses: actions/deploy-pages@v4
   ```

   A 2,000-hand chunk size makes the sample produce multiple chunks, which is
   useful for checking navigation across chunk boundaries. The workflow builds
   `dist/` on the runner and uploads it as a Pages artifact; do not commit
   `dist/`.

2. Commit and push the workflow, `.gitignore`, dashboard source, and the three
   sample report files to the `release` branch. Do not commit `dist/`.

3. In GitHub, open **Settings → Pages** and select **GitHub Actions** as the
   build and deployment source.

4. Open the **Actions** tab, select **Deploy sample dashboard**, and wait for
   both the `build` and `deploy` jobs to succeed. The deployment job reports the
   Pages URL; it is usually `https://<owner>.github.io/<repository>/`.

5. Visit the URL. Confirm that 8,197 winning hands load, then try Next,
   Previous, Random, and jump to hand 2,001 to exercise a different data chunk.

For local testing with the same committed sample inputs:

```bash
venv/bin/python -m pipelines.static_dashboard \
  --reports data/04_reporting/sample \
  --output dist/sample \
  --chunk-size 2000
venv/bin/python -m http.server --directory dist/sample 8000
```
Open <http://127.0.0.1:8000> and stop the server with Ctrl+C when finished.
