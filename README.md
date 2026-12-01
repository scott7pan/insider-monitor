# Insider Signal Monitor

Ranks recent SEC Form 4 insider **purchases** by how much information they are likely to carry, covering what Finviz and OpenInsider leave out:

1. **Size vs wealth.** Each buy is measured against the insider's *observable wealth*: the market value of every position they report to the SEC (in any company) plus 60% of their reported sale proceeds over 10 years. It's labelled *Material* (≥10%), *Meaningful* (2–10%) or *Token*.
2. **Where the money came from.** Code `P` on a Form 4 also covers ESPP buys, 401(k) contributions, dividend reinvestment, director fees or bonuses taken in stock, company-matched buys, and IPO or placement allocations. The classifier reads the purchase's own footnotes and ownership text, compares the price with the market close (a ~15% discount points to ESPP), spots several insiders buying at one identical price (an offering), and catches same-size grants booked as purchases. It also flags 10b5-1 plan buys and buys paid for by selling the same stock in the previous 60 days.
3. **Track record.** It takes every earlier own-cash buy by the same person (in any company), merges buys within 30 days into one decision, and measures the 3/6/12-month return against SPY. The result is shrunk toward zero when there are few buys. It also flags **serial buying into a decline**: 3+ buys over 18+ months, each at a lower price, with the stock now 30%+ below their average cost.
4. **Other signal-quality features:**
   - cluster buying (other insiders using own cash within ±30 days), cut back if other insiders are selling
   - only CEO and CFO purchases are listed (CEO weighs slightly more); other insiders still count for cluster buying and the selling check
   - stake increase %
   - **routine vs opportunistic** (Cohen, Malloy & Pomorski 2012: buyers in the same calendar month every year carry no signal)
   - first buy in 2+ years
   - **reversal** (net seller over the prior 2 years, now buying)
   - drawdown from the 52-week high
   - market-cap bucket
   - late filings
   - margin or pledge language
   - recomputed dollar value when the filer typed a wrong price

All of this goes into one 0–100 score. Every component is visible in the detail panel, and all weights are in `insider/config.py`.

## Running cost: nothing

- **Data:** SEC EDGAR (free, no key). History comes from SEC's quarterly *Insider Transactions Data Sets*, and the daily feed comes from the EDGAR daily index plus each filing's XML.
- **Prices:** yfinance, downloaded in batches. Tickers with no data (delisted, OTC) are skipped for 30 days.
- **Compute:** GitHub Actions on a weekday schedule. The SQLite database lives in the Actions cache.
- **Website:** a static page (`site/index.html` + `site/data.js`) deployed to GitHub Pages. It also opens straight from disk with a double-click.

## Set up

1. Create a GitHub repo and push this folder.
2. **Settings → Secrets → Actions:** add `SEC_USER_AGENT` = `Your Name your@email.com`. SEC blocks requests that don't send one.
3. **Settings → Pages:** set Source to *GitHub Actions*. Pages on a private repo needs a paid GitHub plan. If you don't want that, keep the repo public (the data is public anyway), or point Cloudflare Pages or Netlify at `site/`.
4. **Actions → daily-insider-scan → Run workflow.** The first run is slow: it downloads about 10 years of quarterly bulk files, then reads every Form 4 filed since the last published quarter (about 2 hours at SEC's rate limit), then pulls prices. The job can be resumed: if it times out, the next run carries on from where it stopped. After that, each daily run takes a few minutes.

To run it locally:

```bash
pip install -r requirements.txt
export SEC_USER_AGENT="Your Name your@email.com"
python -m insider backfill --from 2016   # one-off
python -m insider run                    # daily feed + prices + score -> site/data.js
open site/index.html
```

`python scripts/demo.py` builds the page from synthetic data with no network. `python -m pytest tests` runs the tests.

## Known limits

- **Observable wealth is a floor.** It can't see cash, property or private holdings. A buy that is small against it really is small. A buy that is large against it might still be small against everything the person owns. The natural next step is adding salary and bonus from the proxy statement (DEF 14A summary compensation table).
- **Survivorship.** Track records only include companies that still have prices, so insiders at companies that were later delisted look better than they were.
- **Footnote parsing is keyword-based.** The detail panel lists every reason behind each classification, so it can be checked. When a filing gives no footnote, the source shows as *Open market (inferred)*.
- **Joint filings** (fund + general partner + person) are attributed to the natural person.
- Returns are price-only (no dividends) on both the stock and SPY.

This is a research tool built on public filings, not investment advice.

## Layout

```
insider/
  sec.py         EDGAR daily index, Form 4 XML fetch, quarterly bulk loader, tickers, shares outstanding
  parse.py       Form 3/4/5 XML parser
  classify.py    capital-source classifier
  analytics.py   wealth, track record, averaging-down, features, score
  prices.py      price cache (yfinance)
  config.py      weights and thresholds
site/index.html  the website (reads site/data.js)
scripts/demo.py  offline demo / end-to-end test
.github/workflows/daily.yml   GitHub Actions workflow
```
