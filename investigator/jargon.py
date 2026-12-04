"""Presentation-only rewrites; never edit or validate stored investigation answers."""
import re


# Ordered phrases before individual words avoid duplicating "Eye Gel" or losing
# context. Unknown technical syntax stays in JARGON for sentence-level fallback.
REWRITE_MAP = (
    (r'\bqualifying\s+(?:Eye Gel\s+)?Shopify orders\b', 'Shopify Eye Gel orders'),
    (r'\bqualifying\s+Eye Gel\b', 'Eye Gel'),
    (r'\bqualifying orders\b', 'Eye Gel orders'),
    (r'\bqualifying order\b', 'Eye Gel order'),
    (r'\b(?:high|large) z[- ]score\b', 'unusual result'),
    (r'\bbased on (?:the )?z[- ]score\b', 'compared with usual results'),
    (r'\bmedian ingestion lags?\b', 'typical data arrival delay'),
    (r'\bmedian lags\b', 'typical delays'),
    (r'\bmedian lag\b', 'typical delay'),
    (r'\bingestion\b', 'data arrival'),
    (r'\blags\b', 'delays'),
    (r'\blag\b', 'delay'),
    (r'\bcapture\b', 'order match rate'),
    (r'\blinkage\b', 'connecting purchases to visits'),
    (r'\bcohort of\b', 'group of'),
    (r'\bcohorts\b', 'groups of visitors'),
    (r'\bcohort\b', 'group of visitors'),
    (r'\b(?:HogQL|SQL) queries\b', 'reporting checks'),
    (r'\b(?:HogQL|SQL) query\b', 'reporting check'),
    (r'\b(?:HogQL|SQL)\b', 'reporting check'),
    (r'\bAPIs\b', 'data connections'),
    (r'\bAPI\b', 'data connection'),
    (r'\bsource reads\b', 'reporting checks'),
    (r'\bsource read\b', 'reporting check'),
    (r'\bqueries\b', 'reporting checks'),
    (r'\bquery\b', 'reporting check'),
    (r'\bdata health\b', 'reporting reliability'),
    (r'\border[-_ ]IDs\b', 'order references'),
    (r'\border[-_ ]ID\b', 'order reference'),
    (r'\bIDs\b', 'references'),
    (r'\bID\b', 'reference'),
    (r'\bschema\b', 'data format'),
    (r'\bsyntactically valid\b', 'correctly formatted'),
    (r'\bNot checked\b', 'still to check'),
)
_REWRITES = tuple((re.compile(pattern, re.I), replacement) for pattern, replacement in REWRITE_MAP)

# These are ordinary marketing/geography words. Do not discard a campaign,
# price band or a non-US visitor merely because the old filter flagged them.
ALLOWLIST = (r'\bbands?\b', r'\bnon-US\b')
_JARGON_PATTERNS = (
    r'\bz\s*(?:[=<>]|[-+]?\d)|\bz[- ]scores?\b', r'\bingestion\b', r'\blags?\b',
    r'\blinkage\b', r'\bcapture\b', r'\bpacket\b', r'\bHTTP\b', r'\bstatus\s+code\b',
    r'\b(?:posthog_|shopify_|vercel_|gitlab_)\w*', r'\b(?:slack_context|monitor_rows|order_reconciliation)\b',
    r'\bt\d+\b', r'\bon-call\b', r'\bNot checked\b', r'\bqualifying\b', r'\bcohorts?\b',
    r'\bp0\b', r'\bbands?\b', r'\bsource reads?\b', r'\bdata health\b', r'2000×2000',
    r'\bnon-US\b', r'\b(?:order[-_ ]ids?|ids?|queries|query|schema|syntactically)\b',
    r'\b(?:HogQL|SQL|APIs?)\b',
)
JARGON = re.compile('|'.join(p for p in _JARGON_PATTERNS if p not in ALLOWLIST), re.I)
PLAIN_QUESTION = 'What else could explain this result?'
_URL = re.compile(r'https?://[^\s<>|]+')


def rewrite_prose(value: str) -> tuple[str | None, bool]:
    """Return rewritten prose and whether any unresolved sentence was removed.

    Input is already escaped by the renderer. URLs are opaque; rewriting them
    could break a useful link. Numbers and uncertainty in surviving sentences
    are retained, and no diagnosis is supplied by this function.
    """
    kept: list[str]
    kept, removed = [], False
    for sentence in re.split(r'(?<=[.!?])\s+', value):
        parts = re.split('(' + _URL.pattern + ')', sentence)
        for index in range(0, len(parts), 2):
            for pattern, replacement in _REWRITES:
                parts[index] = pattern.sub(replacement, parts[index])
        if any(JARGON.search(part) for part in parts[::2]):
            removed = True
            continue
        rewritten = ''.join(parts)
        if sentence[:1].isupper():
            rewritten = rewritten[:1].upper() + rewritten[1:]
        if rewritten.strip():
            kept.append(rewritten)
    return ' '.join(kept) or None, removed
