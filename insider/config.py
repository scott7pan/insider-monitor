"""Settings. Everything tunable lives here so the scoring stays transparent."""
import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = Path(os.environ.get("INSIDER_DATA_DIR", ROOT / "data"))
DB_PATH = DATA_DIR / "insider.sqlite"
SITE_DIR = ROOT / "site"

# SEC requires a descriptive User-Agent with a contact e-mail.
# Set SEC_USER_AGENT="Your Name your@email.com" (a GitHub Actions secret in CI).
SEC_USER_AGENT = os.environ.get("SEC_USER_AGENT", "")
SEC_MAX_RPS = 5  # SEC fair-access limit is 10/s; bursts near it get 403s for a while

BENCHMARK = "SPY"          # excess returns are measured against this
SMALL_CAP_BENCHMARK = "IWM"

# ---- What counts as "recent" on the site -----------------------------------
LOOKBACK_DAYS_SITE = 90     # purchases shown on the site
MIN_PURCHASE_USD = 25_000   # ignore tiny buys
ROLES_SHOWN = {"CEO", "CFO"}  # only these insiders' purchases are scored and listed
                              # (other insiders still count for cluster buying and selling)

# ---- Track record ------------------------------------------------------------
EPISODE_GAP_DAYS = 30       # buys of one issuer within 30 days = one decision
HORIZONS = {"3m": 63, "6m": 126, "12m": 252}  # trading days
SHRINK_K = 3                # Bayesian shrinkage: mean * n/(n+K)

# ---- Wealth proxy ------------------------------------------------------------
SALE_PROCEEDS_YEARS = 10    # realised sale proceeds counted toward wealth
AFTER_TAX_HAIRCUT = 0.6     # keep 60% of gross proceeds as still-available cash

# ---- Score weights (sum to 1.0) -------------------------------------------
WEIGHTS = {
    "materiality": 0.25,    # purchase vs observable wealth
    "track_record": 0.20,   # insider's past buys vs benchmark
    "cluster": 0.15,        # other insiders buying with own cash
    "role": 0.10,           # CEO/CFO > other officers > directors > funds
    "conviction": 0.10,     # stake increase %
    "opportunistic": 0.10,  # not routine; first buy in years; reversal after selling
    "contrarian": 0.10,     # bought after a drawdown
}

# Multipliers applied to the whole score by capital source (point 2 of the brief)
SOURCE_MULTIPLIER = {
    "own_cash_open_market": 1.00,
    "own_cash_offering": 0.55,      # IPO / placement / rights issue: price set by the deal
    "unclear": 0.80,
    "comp_or_plan": 0.10,           # ESPP, 401(k), DRIP, fees/bonus paid in stock, matched buys
    "not_a_purchase": 0.0,
}
PLAN_10B51_MULTIPLIER = 0.75        # pre-scheduled buys carry less timing information
RECYCLED_MULTIPLIER = 0.7           # buy funded by a recent sale of the same stock
SERIAL_DECLINE_MULTIPLIER = 0.6     # 3+ buys over 1.5+ years, each lower, now >30% under cost
