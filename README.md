# MPF fund comparison

One page comparing the returns, fees and risk of every constituent fund in Hong Kong's MPF schemes, including the DIS funds. Open `docs/index.html` in a browser; it needs no server.

## Sources (all public)

| Data | Source | Changes |
|---|---|---|
| Returns, fees, risk, size | MPFA MPF Fund Platform | Monthly |
| Month-end unit prices since July 2020 | MPFA monthly unit price files | Monthly |
| Daily unit prices | AIA, BCOM, BCT, BEA, BOCI-Prudential, China Life | Each dealing day |

Other trustees' sites block automated access, need a key, or load prices in a way that is not meant for reuse. Their funds update monthly.

## Update

```
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
.venv/bin/python scripts/update.py            # fetch, check, rebuild
.venv/bin/python scripts/update.py --offline  # rebuild from data/
.venv/bin/python scripts/update.py --backfill # also load about a year of past daily prices
```

`.github/workflows/daily.yml` does the same every day at 22:17 Hong Kong time and publishes to GitHub Pages. It needs Settings > Pages > Source set to "GitHub Actions".

## Checks

- If MPFA's site cannot be reached, the update uses the last good copy of its data and the page says so. Daily prices still update.
- Each price file must carry the month it claims, and a table that shrinks by over 10% is rejected.
- Returns implied by the unit prices are compared with MPFA's published returns (1 year, 5 years and each calendar year). Funds that differ by more than rounding are marked on the page and listed in `data/reconciliation.json`. If more than 20 funds differ, the page is not rebuilt.
- Daily prices attach to a fund only when scheme, fund and class names all match, and every daily price that falls on a month-end must equal MPFA's for that day. Otherwise the fund keeps month-end prices only.
- Funds are followed through renames. The ones that needed a manual link are listed at the top of `scripts/update.py`.
