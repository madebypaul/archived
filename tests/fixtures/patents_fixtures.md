# Patent fixtures: where they come from

All records are real. Nothing was typed in by hand. Fetched on 2026-12-20.

## patents_sample.jsonl (9 records)

These use the documented import columns (`publication_number, title, grant_date,
cpc, abstract, description, claims`) plus `verified_url` / `verified_on`.

- `title`, `grant_date`, `cpc` (leaf codes) and `description` come from each
  record's Google Patents page, `https://patents.google.com/patent/US<number>A/en`
  (allowed by robots.txt under `/patent/`). `description` is the page's OCR text,
  cut to the first 3,000 characters.
- `claims` comes from Zenodo, "U.S. Historic Patent Claims, 1836-1975 (Full
  Text)", Bernhard Ganglmair, v1.1.0, CC BY 4.0, doi:10.5281/zenodo.22309679
  (file `patent-claims-us-1870-1899.parquet`, MD5 matches the deposit's
  manifest). The claims are joined in order and cut to 1,500 characters.
- `abstract` is empty because patents from before about 1970 have none.

Patents: US224048, US227326, US231771, US248769, US223815, US226421,
US243467, US230086, US223898 (granted 1880-1881).

The odd titles ("smith", "Samuel day", "James a") are what Google Patents
really stores for these old patents. They are kept on purpose, so the tests
check that the importer finds the printed title in the OCR header instead.

## patents_zenodo_claims.csv (4 patents, 8 rows)

These are rows copied exactly from the same Zenodo file in its own layout
(`patent_id, adate, gdate, claim, dependency, n_lines, text`), with at most 3
claims per patent. US98460 (granted 1870) is included to test the 1880-1995
grant-year check.
