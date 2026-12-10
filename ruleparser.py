"""Deterministic translator: the desk's spoken rule text -> compiled rule.

Follows the desk's published conventions (Rule Language §1.7): fixed outcome
words, numbers in digits, open text in double quotes, fixed boundary words,
"it is not the case that", "is one of / none of", "contains any of these,
ignoring case", explicit grouping ("both ... and", "either ... or",
"all of these:", "any one of these:", "N things ...:").

parse_rule(text) -> (rule, confident)
  rule = {"when": cond, "decision", "reason", "freeze", "stop"}
  confident is False when any part needed a guess; compiler.py then asks the
  free LLM fallback (if configured) and uses this parse only if that fails.
Raises ParseError when the outcome itself cannot be read.
"""
import re
import unicodedata

from engine import FEATURES, OUT4


class ParseError(Exception):
    pass


# --------------------------------------------------------------------------
# Feature signatures, derived from engine.FEATURES (single source of truth)
# --------------------------------------------------------------------------
def _filter_tag(name):
    if name in ("f.dev_big_60m",):
        return "big"
    if name in ("f.small_card_10m",):
        return "small"
    if name in ("f.dev_fail_30m", "f.failed_25m", "f.mins_since_fail") or name.startswith("f.failed_logins_"):
        return "fail"
    if name == "f.mins_since_login":
        return "success"
    if name == "f.out_new_sum_90m":
        return "newpayee"
    return None


SIGS = {}
for _n, _s in FEATURES.items():
    SIGS[_n] = dict(agg=_s["agg"], types=frozenset(_s["types"]), key=_s["key"], field=_s["field"],
                    window=_s["window"], inc=_s["inc"], filt=_filter_tag(_n))

# --------------------------------------------------------------------------
# Vocabulary
# --------------------------------------------------------------------------
REASON_PATS = [
    (r"\bas\s+(?:an?\s+)?account[\s-]*takeovers?\b", "ACCOUNT_TAKEOVER"),
    (r"\bas\s+(?:an?\s+)?mule[\s-]*activit(?:y|ies)\b", "MULE_ACTIVITY"),
    (r"\bas\s+(?:an?\s+)?social[\s-]*engineering(?:\s+scams?)?\b", "SOCIAL_ENGINEERING_SCAM"),
    (r"\bas\s+(?:an?\s+)?card[\s-]*testing\b", "CARD_TESTING"),
    (r"\bas\s+(?:an?\s+)?dormant[\s-]*(?:account\s+)?reactivations?\b", "DORMANT_REACTIVATION"),
    (r"\b(?:with|for)\s+no\s+fraud\s+reasons?\b", "NONE"),
    (r"\bwith(?:out)?\s+(?:a\s+)?reason\s+(?:of\s+)?none\b", "NONE"),
]
DEC_RE = re.compile(r"\b(?:then\s+)?(approve|hold|decline)\s+(?:it|the\s+(?:event|payment|transaction|transfer))\b"
                    r"(?:\s+for\s+(?:the\s+)?analysts?(?:\s+to\s+review)?(?:\s+review)?)?")
FREEZE_RE = re.compile(r"(?:,?\s*(?:and\s+)?(?:also\s+)?(?:then\s+)?)\bfreeze\s+(?:the|their|this|that|the\s+customer's)\s+account\b")
STOP_T_RE = re.compile(r"(?:(?:once|when|if)\s+(?:that|this|it)\s+(?:rule\s+)?(?:matches|fires|applies)\s*,?\s*)?"
                       r"(?:,?\s*(?:and\s+)?(?:then\s+)?)\b(?:don't|do\s+not|dont|never)\s+check\s+any\s+(?:further|more|other|later)\s+rules?\b")
STOP_F_RE = re.compile(r"(?:(?:once|when|if)\s+(?:that|this|it)\s+(?:rule\s+)?(?:matches|fires|applies)\s*,?\s*)?"
                       r"(?:,?\s*(?:and\s+)?(?:then\s+)?)\bkeep\s+checking\s+(?:the\s+)?(?:rest|remaining|other)(?:\s+(?:of\s+the\s+)?rules)?\b")

KIND_WORDS = [
    (r"outgoing\s+payments?", "OUT4"),
    (r"mfs\s+cash[\s-]?outs?", "MFS_CASHOUT"),
    (r"cash[\s-]?outs?", "MFS_CASHOUT"),
    (r"card\s+(?:payments?|transactions?|charges?|purchases?)", "CARD_TXN"),
    (r"bill\s+payments?", "BILL_PAY"),
    (r"bills(?!\s+categor)", "BILL_PAY"),
    (r"transfers?", "TRANSFER"),
    (r"(?:failed\s+|successful\s+|unsuccessful\s+)?log[\s-]?ins?", "LOGIN"),
    (r"device\s+changes?", "DEVICE_CHANGE"),
    (r"sim(?:\s+card)?\s+swaps?", "SIM_SWAP"),
    (r"password\s+resets?", "PASSWORD_RESET"),
    (r"beneficiary\s+adds?", "BENEFICIARY_ADD"),
    (r"salary\s+credits?", "SALARY_CREDIT"),
    (r"incoming\s+remittances?", "REMITTANCE_IN"),
    (r"analyst\s+verdicts?", "ANALYST_VERDICT"),
]
KW_ALT = "|".join("(?:%s)" % p for p, _ in KIND_WORDS)
KIND_LIST_RE = re.compile(
    r"(?:(?:an?|the)\s+)?(?:%s)(?:(?:\s*,\s*(?:or\s+|and\s+)?|\s+or\s+|\s+and\s+)(?:(?:an?|the)\s+)?(?:%s))+" % (KW_ALT, KW_ALT))

SEGMENTS = [(r"expat[\s_-]*famil(?:y|ies)", "EXPAT_FAMILY"), (r"students?", "STUDENT"), (r"salaried", "SALARIED"),
            (r"business(?:es)?", "BUSINESS"), (r"elderly", "ELDERLY"), (r"general", "GENERAL")]
RAILS = ["npsb", "beftn", "rtgs", "internal"]
ENUM_BARE = {"npsb": "NPSB", "beftn": "BEFTN", "rtgs": "RTGS", "internal": "INTERNAL", "online": "ONLINE",
             "pos": "POS", "fraud": "FRAUD", "legit": "LEGIT", "student": "STUDENT", "salaried": "SALARIED",
             "business": "BUSINESS", "elderly": "ELDERLY", "expat_family": "EXPAT_FAMILY", "general": "GENERAL"}
TYPE_NAMES = {"login", "device_change", "sim_swap", "password_reset", "beneficiary_add", "transfer", "mfs_cashout",
              "card_txn", "bill_pay", "salary_credit", "remittance_in", "analyst_verdict"}


# --------------------------------------------------------------------------
# Pre-processing
# --------------------------------------------------------------------------
class Ctx:
    def __init__(self):
        self.quotes = []     # exact quoted strings
        self.lists = []      # value lists
        self.guess = False   # set when something was inferred loosely


def _norm_text(t):
    t = unicodedata.normalize("NFC", t)
    t = (t.replace("“", '"').replace("”", '"').replace("„", '"')
         .replace("‘", "'").replace("’", "'").replace("–", "-").replace("—", " - ")
         .replace(" ", " "))
    return t


def _protect_quotes(t, ctx):
    def rep(m):
        ctx.quotes.append(m.group(1))
        return " qq%dqq " % (len(ctx.quotes) - 1)
    return re.sub(r'"([^"]*)"', rep, t)


ELEM = r"(?:the\s+(?:number|string|boolean|value)\s+)?(?:qq\d+qq|-?\d+|true|false|null|npsb|beftn|rtgs|internal|online|pos|fraud|legit|\d\d-\d\d|60\+)"
LIST_SEP = r"(?:\s*,\s*(?:and\s+|or\s+)?|\s+or\s+|\s+and\s+)"
LIST_RE = re.compile(r"(?P<intro>\b(?:is|are|was|be)?\s*(?:not\s+)?(?:one|none|any)\s+of(?:\s+(?:these|the\s+following)(?:\s+values?)?)?"
                     r"(?:\s*,\s*ignoring\s+case)?\s*:?\s*|\bcontains?\s+(?:any|one)\s+of(?:\s+(?:these|the\s+following)(?:\s+values?)?)?(?:\s*,\s*ignoring\s+case)?\s*:?\s*)"
                     r"(?P<items>%s(?:%s%s)*)" % (ELEM, LIST_SEP, ELEM))


def _elem_value(s, ctx):
    s = s.strip()
    m = re.match(r"the\s+(number|string|boolean|value)\s+(.*)$", s)
    typ = None
    if m:
        typ, s = m.group(1), m.group(2).strip()
    q = re.fullmatch(r"qq(\d+)qq", s)
    if q:
        return ctx.quotes[int(q.group(1))]
    if re.fullmatch(r"-?\d+", s):
        return str(int(s)) if typ == "string" else int(s)
    if s in ("true", "false"):
        return s == "true"
    if s == "null":
        return None
    if s in ENUM_BARE:
        return ENUM_BARE[s]
    if re.fullmatch(r"\d\d-\d\d|60\+", s):
        return s
    return s


def _protect_lists(t, ctx):
    # empty lists / groups, said as one with what they give
    t = re.sub(r"\b(?:is|are)?\s*(?:not\s+)?one\s+of\s+an\s+empty\s+list(?:\s+of\s+values)?(?:\s*,?\s*which\s+is\s+(?:never|always)\s+true)?",
               " opin_ llE ", t)
    t = re.sub(r"\b(?:is|are)?\s*none\s+of\s+an\s+empty\s+list(?:\s+of\s+values)?(?:\s*,?\s*which\s+is\s+(?:never|always)\s+true)?",
               " opnotin_ llE ", t)
    t = re.sub(r"\bcontains?\s+(?:any|one)\s+of\s+an\s+empty\s+list(?:\s+of\s+(?:values|words|strings))?(?:\s*,?\s*ignoring\s+case)?(?:\s*,?\s*which\s+is\s+(?:never|always)\s+true)?",
               " opcontains_ llE ", t)
    t = re.sub(r"\ball\s+of\s+an\s+empty\s+list\s+of\s+conditions(?:\s+(?:are|is)\s+(?:met|true))?(?:\s*,?\s*which\s+is\s+always\s+true)?",
               " ccTRUE ", t)
    t = re.sub(r"\b(?:any|one)\s+(?:one\s+)?of\s+an\s+empty\s+list\s+of\s+conditions(?:\s+(?:is|are)\s+(?:met|true))?(?:\s*,?\s*which\s+is\s+never\s+true)?",
               " ccFALSE ", t)

    def rep(m):
        intro = m.group("intro")
        items = re.split(LIST_SEP, m.group("items"))
        vals = [_elem_value(x, ctx) for x in items if x.strip()]
        ctx.lists.append(vals)
        if re.search(r"contain", intro):
            op = "opcontains_"
        elif re.search(r"\bnone\b|\bnot\b", intro):
            op = "opnotin_"
        else:
            op = "opin_"
        return " %s ll%d " % (op, len(ctx.lists) - 1)
    return LIST_RE.sub(rep, t)


def _protect_kinds(t):
    def rep(m):
        return " " + re.sub(r"\s*,\s*(?:or\s+|and\s+)?|\s+or\s+|\s+and\s+", " _or_ ", m.group(0)) + " "
    t = KIND_LIST_RE.sub(rep, t)
    # parentheticals never carry grouping
    def par(m):
        inner = re.sub(r"\s*,\s*", " _c_ ", m.group(1))
        inner = re.sub(r"\bor\b", "_or_", inner)
        inner = re.sub(r"\band\b", "_and_", inner)
        return " ( " + inner + " ) "
    return re.sub(r"\(([^()]*)\)", par, t)


def _preprocess(cond, ctx):
    t = cond
    t = re.sub(r"\bor\s+more\b", " ormore ", t)
    t = re.sub(r"\bor\s+(?:less|fewer)\b", " orless ", t)
    t = re.sub(r"\bor\s+(?:greater|higher|above)\b", " ormore ", t)
    t = re.sub(r"\(?\s*both\s+ends\s+(?:of\s+the\s+window\s+)?(?:are\s+)?(?:included|inclusive|counted)\s*\)?", " ", t)
    t = re.sub(r"\b(?:in\s+)?the\s+(\d+)\s+minutes?\s+up\s+to\s+and\s+including\s+(?:this|the\s+current)(?:\s+(?:one|event|payment|transfer|transaction))?\b",
               r" in the \1 minutes before this one zzinc ", t)
    t = re.sub(r"^\s*,\s*", " ", t)
    t = re.sub(r",\s*((?:in|within|during|over)\s+the\s+(?:last\s+|past\s+)?\d+\s+minutes?\s+(?:before|leading\s+up\s+to|prior\s+to|preceding)\s+(?:this|the\s+current|it)(?:\s+(?:one|event|payment|transfer|transaction))?)\s*,", r" \1 ", t)
    t = re.sub(r"^\s*((?:in|within|during|over)\s+the\s+(?:last\s+|past\s+)?\d+\s+minutes?\s+(?:before|leading\s+up\s+to|prior\s+to|preceding)\s+(?:this|the\s+current|it)(?:\s+(?:one|event|payment|transfer|transaction))?)\s*,", r" \1 ", t)
    t = re.sub(r"\b(?:is|are|was)\s+missing\s+or\s+null\b|\b(?:is|are|was)\s+null\s+or\s+missing\b", " is missing ", t)
    t = re.sub(r",?\s*\b(?:not\s+counting|excluding|apart\s+from|besides|other\s+than|without\s+counting)\s+(?:this|the\s+current)(?:\s+(?:one|event|payment|transfer|cash[\s-]?out|card\s+payment|bill\s+payment|transaction))?(?:\s+itself)?\b\s*,?", " zzexc ", t)
    t = re.sub(r"\b(?:this|the\s+current)\s+(?:one|event|payment|transfer|transaction)\s+(?:is\s+)?not\s+(?:included|counted)\b", " zzexc ", t)
    t = re.sub(r",?\s*\b(?:including|counting|together\s+with|plus)\s+(?:this|the\s+current)(?:\s+(?:one|event|payment|transfer|cash[\s-]?out|card\s+payment|bill\s+payment|transaction))?(?:\s+itself)?(?:\s+(?:too|as\s+well|also))?\b\s*,?", " zzinc ", t)
    t = re.sub(r",?\s*\b(?:with\s+)?(?:this|the\s+current)\s+(?:one|event|payment|transfer|cash[\s-]?out|card\s+payment|bill\s+payment|transaction)(?:\s+itself)?\s+(?:included|also\s+counts?|counts?\s+too|counted|counts?\s+as\s+well|being\s+counted)\b\s*,?", " zzinc ", t)
    t = _protect_lists(t, ctx)
    t = _protect_kinds(t)
    t = re.sub(r"\bit(?:\s+is|'s)\s+not\s+(?:the\s+case|true)\s+that\b", " ggNOT ", t)
    # filler connectives that carry no logic
    t = re.sub(r"\bon\s+top\s+of\s+(?:all\s+|both\s+)?(?:of\s+)?(?:those|these|that|this|them)(?:\s+(?:two|three|conditions?|things?))?\s*,?", " ", t)
    t = re.sub(r"\bin\s+addition(?:\s+to\s+(?:that|those|this))?\s*,?", " ", t)
    t = re.sub(r"\bas\s+well\s+as\b", " and ", t)
    t = re.sub(r"\b(?:at\s+the\s+same\s+time|besides\s+that|on\s+top|too|as\s+well)\b", " ", t)
    # group openers
    t = re.sub(r"\b(?:all|each|every\s+one)\s+of\s+(?:these|the\s+following)(?:\s+(?:things|conditions))?(?:\s+(?:are\s+true|hold|apply|are\s+met|come\s+together))?\s*:", " ggALL : ", t)
    t = re.sub(r"\b(?:any|at\s+least)\s+one\s+of\s+(?:these|the\s+following)(?:\s+(?:things|conditions))?(?:\s+(?:is\s+true|holds|applies|is\s+met))?\s*:", " ggANY : ", t)
    t = re.sub(r"\bany\s+of\s+(?:these|the\s+following)(?:\s+(?:things|conditions))?(?:\s+(?:is\s+true|holds|applies|is\s+met))?\s*:", " ggANY : ", t)
    num_words = {"two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "2": 2, "3": 3, "4": 4, "5": 5, "6": 6}

    def nthings(m):
        return " ggALL%d : " % num_words[m.group(1)]
    t = re.sub(r"\b(?:these\s+|the\s+following\s+|all\s+)?(two|three|four|five|six|[2-6])\s+(?:things|conditions)(?:\s+(?:all\s+)?(?:come\s+together|are\s+(?:all\s+)?true|hold|apply|are\s+(?:all\s+)?met|happen(?:\s+together)?|line\s+up))?\s*:", nthings, t)
    t = re.sub(r"\bboth\s+of\s+(?:these|the\s+following|them)(?:\s+(?:things|conditions))?(?:\s+(?:are\s+(?:true|met)|hold|apply|come\s+together|happen))?\s*:", " ggALL2 : ", t)
    t = re.sub(r"\beither\s+of\s+(?:these|the\s+following|them)(?:\s+(?:things|conditions))?(?:\s+(?:is\s+(?:true|met)|holds|applies))?\s*:", " ggANY : ", t)
    t = re.sub(r"\bboth\s+(?=.*\band\b)", " ggBOTH ", t)
    t = re.sub(r"\beither\b", " ggEITHER ", t)
    return t


# --------------------------------------------------------------------------
# Outcome
# --------------------------------------------------------------------------
def _outcome(t):
    decs = DEC_RE.findall(t)
    if len(set(decs)) != 1:
        raise ParseError("decision not found exactly once: %r" % (decs,))
    decision = decs[0].upper()
    reasons = []
    for pat, code in REASON_PATS:
        for m in re.finditer(pat, t):
            reasons.append((m.start(), m.end(), code))
    codes = {r[2] for r in reasons}
    if len(codes) != 1:
        raise ParseError("reason not found exactly once: %r" % codes)
    reason = reasons[0][2]
    freeze = bool(FREEZE_RE.search(t)) and not re.search(r"\b(?:don't|do\s+not|without)\s+freez", t)
    st = bool(STOP_T_RE.search(t))
    sf = bool(STOP_F_RE.search(t))
    if st == sf:
        raise ParseError("stop flag unclear")
    return decision, reason, freeze, st, reasons


def _strip_outcome(t, reasons):
    for s, e, _ in sorted(reasons, reverse=True):
        t = t[:s] + " " + t[e:]
    t = STOP_T_RE.sub(" ;; ", t)
    t = STOP_F_RE.sub(" ;; ", t)
    t = FREEZE_RE.sub(" ", t)
    t = DEC_RE.sub(" @@DEC@@ ", t)
    t = re.sub(r"\b(?:once|when|if)\s+(?:that|this|it)\s+(?:rule\s+)?(?:matches|fires|applies)\b", " ", t)
    # The condition is the part before the decision (If/When C, then OUTCOME)
    # or after it (OUTCOME when/if C).
    before, _, after = t.partition("@@DEC@@")

    def clean(x):
        x = re.sub(r"[;.,\s]+$", "", re.sub(r"^[;.,\s]+", "", x))
        x = re.sub(r"\s+", " ", x)
        return x.strip()
    before, after = clean(before), clean(after)
    after = re.sub(r"\s*;;.*$", "", after)  # anything after the stop sentence is not condition
    before = re.sub(r"^.*;;\s*", "", before)
    after = clean(re.sub(r"^(?:and\s+|then\s+)+", "", after))
    before = clean(re.sub(r"(?:,?\s*(?:and\s+)?then)$", "", before))
    before = clean(re.sub(r",?\s*and$", "", before))
    lead = r"^(?:only\s+)?(?:if|when|whenever|in\s+case|where|provided\s+that|as\s+soon\s+as)\b\s*"
    if before and after:
        # e.g. "If C1, hold it ..., when C2" is not a desk form; prefer the side starting with if/when
        if re.match(lead, after) and not re.match(lead, before):
            before = ""
        else:
            after = ""
    cond = before or after
    cond = re.sub(lead, "", cond).strip()
    cond = re.sub(r"^(?:it\s+)?(?:matches\s+)?(?:when|if)\s+", "", cond)
    return cond


# --------------------------------------------------------------------------
# Grouping parser
# --------------------------------------------------------------------------
TOK_RE = re.compile(r"ggALL\d?|ggANY|ggBOTH|ggEITHER|ggNOT|ccTRUE|ccFALSE|[,;:.]|[^\s,;:.]+(?:\.\d+)?")


def _tokens(t):
    out = []
    for m in TOK_RE.finditer(t):
        tok = m.group(0)
        out.append(tok)
    return out


class _P:
    def __init__(self, toks, ctx):
        self.t = toks
        self.i = 0
        self.ctx = ctx

    def peek(self, k=0):
        j = self.i + k
        return self.t[j] if j < len(self.t) else None

    def at_end(self):
        return self.i >= len(self.t)

    def skip_punct(self):
        while self.peek() in (",", ";", ":"):
            self.i += 1

    # sequence of items joined by and / or / commas
    def seq(self, closers=(), max_items=None, default="all"):
        items, joins = [], []
        while not self.at_end():
            self.skip_punct()
            if self.at_end() or self.peek() in closers:
                break
            while self.peek() in ("and", "or") and not items:
                self.i += 1
            items.append(self.item(stop={"and", "or", ",", ";", "."} | set(closers)))
            if max_items and len(items) >= max_items:
                break
            # separator
            j = None
            while self.peek() in (",", ";", ".", "and", "or"):
                tok = self.t[self.i]
                if tok in ("and", "or"):
                    j = tok
                self.i += 1
            if self.at_end() or self.peek() in closers:
                break
            joins.append(j or ",")
        kinds = {j for j in joins if j in ("and", "or")}
        if len(items) == 1:
            return items[0]
        if kinds == {"or"}:
            return {"any": items}
        if len(kinds) > 1:
            self.ctx.guess = True
        if default == "any" and not ("and" in kinds):
            return {"any": items}
        return {"all": items}

    def item(self, stop):
        tok = self.peek()
        if tok == "ggNOT":
            self.i += 1
            return {"not": self.item(stop)}
        if tok == "ggBOTH":
            self.i += 1
            a = self.item(stop={"and"} | (stop - {"and", "or"}) - {","})
            if self.peek() == ",":
                self.i += 1
            if self.peek() == "and":
                self.i += 1
            else:
                self.ctx.guess = True
            b = self.item(stop)
            return {"all": [a, b]}
        if tok == "ggEITHER":
            self.i += 1
            parts = [self.item(stop={"or"} | (stop - {"and", "or"}) - {","})]
            while True:
                if self.peek() == "," and self.peek(1) == "or":
                    self.i += 1
                if self.peek() == "or":
                    self.i += 1
                    parts.append(self.item(stop={"or"} | stop))
                else:
                    break
            if len(parts) < 2:
                self.ctx.guess = True
            return {"any": parts} if len(parts) > 1 else parts[0]
        if tok and tok.startswith("ggALL"):
            self.i += 1
            n = int(tok[5:]) if len(tok) > 5 else None
            self.skip_punct()
            return self.seq(max_items=n, default="all") if n else self.seq(default="all")
        if tok == "ggANY":
            self.i += 1
            self.skip_punct()
            return self.seq(default="any")
        if tok == "ccTRUE":
            self.i += 1
            return {"all": []}
        if tok == "ccFALSE":
            self.i += 1
            return {"any": []}
        words = []
        while not self.at_end() and self.peek() not in stop:
            if self.peek() in ("ggBOTH", "ggEITHER", "ggNOT") and words:
                break
            words.append(self.t[self.i])
            self.i += 1
        if any(w in ("these", "following", "things", "conditions") for w in words):
            self.ctx.guess = True
        return _leaf(" ".join(words), self.ctx)


# --------------------------------------------------------------------------
# Leaf: "<subject> <comparison> <value>"
# --------------------------------------------------------------------------
NUM_RE = re.compile(
    r"(?P<pre>\b(?:at\s+least|no\s+more\s+than|not\s+more\s+than|no\s+fewer\s+than|no\s+less\s+than|not\s+less\s+than|"
    r"more\s+than|greater\s+than|higher\s+than|larger\s+than|bigger\s+than|less\s+than|fewer\s+than|lower\s+than|smaller\s+than|exactly|equal\s+to)\s+)?"
    r"(?P<typ>the\s+number\s+)?(?P<num>-?\d+)(?![\d-])"
    r"(?P<unit>(?:\s+(?:taka|tk|bdt|minutes?|mins?|days?|times?|percent|per\s+cent|%|hours?|outgoing|transfers?|payments?|logins?|cash[\s-]?outs?|failed|different|distinct))*)"
    r"(?P<ago>\s+(?:ago|old))?"
    r"(?P<post>\s+(?:ormore|orless))?"
    r"(?P<unit2>(?:\s+(?:taka|tk|minutes?|mins?|days?|times?|percent|%))*)"
    r"(?P<ago2>\s+ago)?")
WINDOW_RE = re.compile(
    r"\b(?:in|within|during|over|across|inside)?\s*(?:the\s+)?(?:last\s+|past\s+|previous\s+|preceding\s+)?(?P<n>\d+)\s+minutes?"
    r"(?:\s+(?:window|period))?\s+(?:just\s+)?(?:before|leading\s+up\s+to|prior\s+to|preceding|up\s+to|ahead\s+of)\s+"
    r"(?:this|the\s+current|it|now)(?:\s+(?:one|event|payment|transfer|cash[\s-]?out|card\s+payment|bill\s+payment|transaction|login))?\b"
    r"|\b(?:in|within|during|over)\s+the\s+(?:last|past|previous|preceding)\s+(?P<n2>\d+)\s+minutes?\b")

PRE_OP = {"at least": "gte", "no more than": "lte", "not more than": "lte", "no fewer than": "gte",
          "no less than": "gte", "not less than": "gte", "more than": "gt", "greater than": "gt",
          "higher than": "gt", "larger than": "gt", "bigger than": "gt", "less than": "lt", "fewer than": "lt",
          "lower than": "lt", "smaller than": "lt", "exactly": "eq", "equal to": "eq"}


def _q(s, ctx):
    m = re.search(r"qq(\d+)qq", s)
    return ctx.quotes[int(m.group(1))] if m else None


def _kinds(s):
    found = set()
    login_fail = login_ok = False
    for pat, k in KIND_WORDS:
        for m in re.finditer(r"\b(?:%s)\b" % pat, s):
            found.add(k)
    if re.search(r"\b(?:failed|unsuccessful|failing)\b|\bfail(?:ed|s)?\s+to\s+log\b|\bfailed\s+to\s+sign\b", s):
        found.add("LOGIN")
        login_fail = True
    elif re.search(r"\bsuccessful(?:ly)?\b|\bsucceeded\b|\bworked\b", s) and re.search(r"log|sign", s):
        found.add("LOGIN")
        login_ok = True
    elif re.search(r"\blogged\s+in\b|\bsigned\s+in\b|\blog\s+in\b", s):
        found.add("LOGIN")
    if re.search(r"\bsim\b.*\bswap|\bswapped\b", s):
        found.add("SIM_SWAP")
    if re.search(r"\bpassword\b.*\breset\b|\breset\b.*\bpassword\b", s):
        found.add("PASSWORD_RESET")
    if re.search(r"\bchanged?\b.*\bdevice\b|\bdevice\b.*\bchange", s) and not re.search(r"\bdifferent\s+devices\b", s):
        found.add("DEVICE_CHANGE")
    if re.search(r"\b(?:sent|made|paid|spent|moved)\b", s) and not found and re.search(r"\bpayments?\b", s):
        found.add("OUT4")
    types = set()
    for k in found:
        types |= set(OUT4) if k == "OUT4" else {k}
    filt = "fail" if login_fail else ("success" if login_ok else None)
    return frozenset(types), filt


def _key(s):
    if re.search(r"\b(?:same|this|that|the)\s+device\b|\bon\s+(?:a|one)\s+device\b|\bdevice\s+(?:has|had|was)\b|\bfrom\s+the\s+device\b", s):
        if not re.search(r"\bdifferent\s+devices\b", s):
            return "device_id"
    if re.search(r"\b(?:same|this|that|the)\s+card\b", s):
        return "card_id"
    if re.search(r"\b(?:same|this|that|the)\s+(?:payee|recipient|receiving\s+account|beneficiary)\b|\bpayee(?:'s)?\s+account\b|\bto\s+(?:the\s+)?same\s+(?:payee|account)\b", s):
        return "counterparty.account_id"
    if re.search(r"\b(?:same|this|that)\s+account\b|\bthe\s+account\b|\baccount\s+(?:has|had)\b", s):
        return "account_id"
    if re.search(r"\b(?:same|this|that|the)\s+customer\b|\bcustomer\b|\bthey\b|\btheir\b", s):
        return "customer.id"
    return None


def _measure(s, unit):
    if re.search(r"\b(?:different|distinct|separate|unique)\b", s):
        return "distinct"
    if re.search(r"\b(?:largest|biggest|highest|maximum|max|single\s+largest|largest\s+single)\b", s):
        return "max"
    if re.search(r"\b(?:total|totals|totalling|totaling|sum|combined|add(?:s|ed)?\s+up|altogether|in\s+all|summed|amount(?:s|ed)?\s+to)\b", s):
        return "sum"
    if re.search(r"\bminutes?\s+(?:since|ago|have\s+passed|has\s+passed|had\s+passed|passed|elapsed)\b|\bsince\b", s) \
            or (unit and re.search(r"minute", unit) and re.search(r"\bago\b", s + " " + unit)):
        return "mins_since"
    if re.search(r"\b(?:memo|note|message|method|new\s+device)\b", s) and \
            re.search(r"\b(?:latest|last|most\s+recent|previous|earlier|prior)\b", s):
        return "latest"
    if re.search(r"\bnumber\s+of\b|\bhow\s+many\b|\btimes\b|\bcount\b", s) or (unit and re.search(r"times", unit)):
        return "count"
    return None


def _distinct_field(s):
    if re.search(r"\bdifferent\s+(?:mfs\s+)?agents?\b|\bagents?\b", s):
        return "agent_id"
    if re.search(r"\bdifferent\s+devices?\b|\bdevices?\b.*\blog", s) and not re.search(r"\bsame\s+device\b", s):
        return "device_id"
    if re.search(r"\bdifferent\s+(?:customers?|people|persons?|users?)\b", s):
        return "customer.id"
    if re.search(r"\bdifferent\s+(?:sending\s+)?(?:accounts?|senders?|payers?)\b|\bsenders?\b|\bpayers?\b", s):
        return "account_id"
    return None


def _feature(s, kinds, lfilt, window, inc_flag, filt_extra, unit, ctx):
    """Return a feature keyword, 'undefined.*' if none fits, or None if this is not a feature."""
    measure = _measure(s, unit)
    if measure == "count" and re.search(r"\b(?:taka|tk|bdt)\b", unit or ""):
        measure = "sum"  # a Taka threshold is never a count
    if measure is None and window is not None:
        measure = "count" if not re.search(r"\bamount\b", s) else None
    if measure is None:
        return None
    if measure == "latest":
        if re.search(r"\bmethod\b", s):
            kinds = frozenset({"PASSWORD_RESET"})
        elif re.search(r"\bnew\s+device\b", s):
            kinds = frozenset({"DEVICE_CHANGE"})
    if measure == "mins_since" and not kinds:
        return None
    filt = lfilt or filt_extra
    if re.search(r"\b(?:new|first[\s-]time)\s+payees?\b|\bpayees?\b.*\bnever\b|\bnever\s+(?:paid|sent)\b", s) and measure == "sum":
        filt = "newpayee"
    cands = []
    for name, g in SIGS.items():
        if g["agg"] != measure:
            continue
        if kinds and g["types"] != kinds:
            continue
        if not kinds and measure != "latest":
            continue
        if (g["window"] or None) != (window or None):
            continue
        if g["filt"] != filt:
            continue
        cands.append(name)
    if not cands and filt is None and kinds == frozenset({"LOGIN"}) and measure == "mins_since":
        cands = [n for n, g in SIGS.items() if g["agg"] == measure and g["types"] == kinds and g["filt"] == "success"]
        ctx.guess = True
    if measure == "distinct" and len(cands) > 1:
        fld = _distinct_field(s)
        if fld:
            cands = [c for c in cands if SIGS[c]["field"] == fld] or cands
    if measure == "latest" and len(cands) > 1:
        if re.search(r"\bmemo|note|message\b", s):
            cands = [c for c in cands if SIGS[c]["field"] == "memo"]
    if len(cands) > 1:
        k = _key(s)
        if k:
            narrowed = [c for c in cands if SIGS[c]["key"] == k]
            if narrowed:
                cands = narrowed
    if len(cands) > 1:
        want_inc = inc_flag == "inc"
        narrowed = [c for c in cands if SIGS[c]["inc"] == want_inc]
        if narrowed:
            cands = narrowed
    if len(cands) == 1:
        return cands[0]
    ctx.guess = True
    if not cands:
        return "undefined.feature"
    return sorted(cands)[0]


def _enum_value(fact, s, ctx):
    if fact == "event.customer.segment":
        for pat, code in SEGMENTS:
            if re.search(r"\b%s\b" % pat, s):
                return code
    if fact == "event.rail":
        for r in RAILS:
            if re.search(r"\b%s\b" % r, s):
                return r.upper()
    if fact == "event.entry_mode":
        if re.search(r"\bonline\b", s):
            return "ONLINE"
        if re.search(r"\bpoint\s+of\s+sale\b|\bpos\b|\bin\s+(?:person|store|a\s+shop)\b|\bterminal\b", s):
            return "POS"
    if fact == "event.customer.age_band":
        m = re.search(r"(\d\d)\s*(?:-|to|and)\s*(\d\d)", s)
        if m:
            return "%s-%s" % (m.group(1), m.group(2))
        if re.search(r"\b60\b", s):
            return "60+"
    if fact == "event.verdict":
        if re.search(r"\bfraud\b", s):
            return "FRAUD"
        if re.search(r"\blegit", s):
            return "LEGIT"
    return None


def _leaf(raw, ctx):
    s = " " + raw.strip() + " "
    s = re.sub(r"\s+", " ", s)
    if not raw.strip():
        ctx.guess = True
        return {"fact": "undefined.empty", "op": "eq", "value": True}
    inc_flag = "inc" if "zzinc" in s else ("exc" if "zzexc" in s else None)
    s = s.replace("zzinc", " ").replace("zzexc", " ")

    # ---- operator & value ----
    op, value, has_value = None, None, False
    m = re.search(r"\b(opin_|opnotin_|opcontains_)\s+ll(\d+|E)\b", s)
    if m:
        op = {"opin_": "in", "opnotin_": "not_in", "opcontains_": "contains_any"}[m.group(1)]
        value = [] if m.group(2) == "E" else list(ctx.lists[int(m.group(2))])
        has_value = True
        s = s[:m.start()] + " " + s[m.end():]
    if op is None and re.search(r"\b(?:is|are|was)\s+(?:missing\s+or\s+null|null\s+or\s+missing|missing|absent|not\s+set|empty\s+or\s+missing)\b", s):
        op, value, has_value = "is_missing", None, True
        s = re.sub(r"\b(?:is|are|was)\s+(?:missing\s+or\s+null|null\s+or\s+missing|missing|absent|not\s+set|empty\s+or\s+missing)\b", " ", s)

    window = None
    wm = WINDOW_RE.search(s)
    if wm:
        window = int(wm.group("n") or wm.group("n2"))
        s = s[:wm.start()] + " " + s[wm.end():]

    neg = None
    if op is None:
        mm = re.search(r"\b(?:is|are|was)\s+(?:not\s+equal\s+to|something\s+other\s+than|anything\s+other\s+than|different\s+from|other\s+than)\s+"
                       r"|\b(?:isn't|is\s+not|does\s+not\s+equal|doesn't\s+equal|not\s+equal\s+to)\s+(?:equal\s+to\s+)?", s)
        if mm:
            neg = mm
    if op is None:
        # typed literal values
        lit = re.search(r"(?:\bthe\s+(?P<t>string|number|boolean|value)\s+)?(?:qq(?P<q>\d+)qq|\b(?P<b>true|false|null)\b)", s)
        if lit and (lit.group("q") is not None or lit.group("b") is not None):
            if lit.group("q") is not None:
                value = ctx.quotes[int(lit.group("q"))]
            else:
                value = {"true": True, "false": False, "null": None}[lit.group("b")]
            has_value = True
            op = "neq" if neg else "eq"
            s = s[:lit.start()] + " " + s[lit.end():]
            if neg:
                s = s.replace(neg.group(0), " ")
        elif lit is None:
            tn = re.search(r"\bthe\s+number\s+(-?\d+)\b", s)
            if tn:
                value, has_value = int(tn.group(1)), True
                op = "neq" if neg else "eq"
                s = s[:tn.start()] + " " + s[tn.end():]

    num_hits = []
    if op is None:
        for nm in NUM_RE.finditer(s):
            num_hits.append(nm)
    unit = ""
    filt_extra = None
    if op is None and num_hits:
        # amount filters inside a feature ("of 10000 Taka or more each")
        if len(num_hits) > 1:
            keep = []
            for nm in num_hits:
                n = int(nm.group("num"))
                o = PRE_OP.get(re.sub(r"\s+", " ", (nm.group("pre") or "").strip())) or \
                    ({" ormore": "gte", " orless": "lte"}.get(re.sub(r"\s+", " ", nm.group("post") or "")))
                if n == 10000 and o == "gte" and filt_extra is None:
                    filt_extra = "big"
                elif n == 100 and o == "lte" and filt_extra is None:
                    filt_extra = "small"
                else:
                    keep.append(nm)
            if len(keep) != 1:
                ctx.guess = True
            num_hits = keep or num_hits[-1:]
        nm = num_hits[0]
        n = int(nm.group("num"))
        pre = re.sub(r"\s+", " ", (nm.group("pre") or "").strip())
        post = (nm.group("post") or "").strip()
        o = PRE_OP.get(pre) if pre else None
        if post == "ormore":
            o = "gte"
        elif post == "orless":
            o = "lte"
        if o is None:
            o = "neq" if neg else "eq"
        op, value, has_value = o, n, True
        unit = " ".join(x for x in (nm.group("unit"), nm.group("ago"), nm.group("unit2"), nm.group("ago2")) if x)
        s = s[:nm.start()] + " " + (nm.group("unit") or "") + " " + (nm.group("ago") or "") + " " + \
            (nm.group("unit2") or "") + " " + (nm.group("ago2") or "") + " " + s[nm.end():]
        if neg:
            s = s.replace(neg.group(0), " ")
    elif len(num_hits) == 0 and op is not None and filt_extra is None:
        for nm in NUM_RE.finditer(s):  # filter number left in an in/contains leaf
            n = int(nm.group("num"))
            if n in (10000, 100):
                filt_extra = "big" if n == 10000 else "small"

    s = re.sub(r"\s+", " ", s).strip()
    fact = _fact(s, op, value, has_value, window, inc_flag, filt_extra, unit, ctx)

    # enum values said in plain words
    if not has_value:
        ev = _enum_value(fact, s, ctx)
        if ev is not None:
            op, value, has_value = "eq", ev, True
            if re.search(r"\bnot\b|\bisn't\b|\bother\s+than\b", s):
                op = "neq"
    if fact == "event.customer.age_band" and op in ("gte",) and value == 60:
        op, value = "eq", "60+"
    if not has_value:
        b = _implied_bool(fact, s)
        if b is None:
            ctx.guess = True
            op, value = "eq", True
        else:
            op, value = "eq", b
    if op in ("gt", "gte", "lt", "lte") and not isinstance(value, int):
        ctx.guess = True
    if fact in ("counterparty.is_new", "counterparty.confirmed_fraud", "txn.geo_is_home") and \
            op in ("gt", "gte", "lt", "lte") and isinstance(value, int):
        # "a transfer to a new payee of 50000 Taka or more": two conditions in one clause
        ctx.guess = True
        b = _implied_bool(fact, s)
        return {"all": [{"fact": fact, "op": "eq", "value": True if b is None else b},
                        {"fact": "event.amount", "op": op, "value": value}]}
    return {"fact": fact, "op": op, "value": value}


def _implied_bool(fact, s):
    neg = bool(re.search(r"\b(?:not|isn't|wasn't|hasn't|never\s+been|away\s+from|outside|other\s+than|elsewhere)\b", s))
    if fact == "counterparty.is_new":
        if re.search(r"\bnever\b|\bnew\b|\bfirst\s+time\b|\bnot\s+(?:paid|sent)\b|\bhas\s+not\b|\bhaven't\b|\bhasn't\b", s):
            return True
        if re.search(r"\b(?:already|before|previously|known|existing)\b", s):
            return False
        return True
    if fact == "txn.geo_is_home":
        return not neg
    if fact == "counterparty.confirmed_fraud":
        return not neg
    if fact == "event.success":
        return not re.search(r"\bfail", s)
    return None


def _fact(s, op, value, has_value, window, inc_flag, filt_extra, unit, ctx):
    kinds, lfilt = _kinds(s)
    # ---- built-ins with very specific wording ----
    if re.search(r"\bconfirmed\b", s) and re.search(r"\bfraud", s):
        return "counterparty.confirmed_fraud"
    if re.search(r"\bbeneficiar|\bsaved\b.*\bpayee|\badded\b.*\bpayee|\bpayee\b.*\b(?:saved|added)\b", s) and \
            (re.search(r"\bminutes?\b", s + " " + unit) or op in ("gt", "gte", "lt", "lte")):
        return "counterparty.mins_since_beneficiary_add"
    if re.search(r"\bdays?\b", s + " " + unit) and re.search(r"\bfirst\b", s) and re.search(r"\bpa(?:id|y)|\bsent\b|\bpayee\b|\bseen\b", s):
        return "counterparty.first_seen_days"
    if re.search(r"\bdate\b", s) and re.search(r"\bfirst\b", s):
        return "event.counterparty.first_seen"
    if re.search(r"\bpercent|%|\bpercentage\b|\bper\s+cent\b", s + " " + unit) and re.search(r"\bmonthly\b|\baverage\b", s):
        return "txn.amount_pct_of_monthly_avg"

    feat = _feature(s, kinds, lfilt, window, inc_flag, filt_extra, unit, ctx)
    if feat is not None:
        return feat
    if window is not None:
        ctx.guess = True
        return "undefined.windowed"

    if re.search(r"\bnever\s+(?:paid|sent|transferred)|\bnew\s+payee|\bpayee\s+(?:is|was)\s+(?:a\s+)?new\b|\bnot\s+(?:paid|sent)\s+(?:to\s+)?(?:this|the)\s+payee|"
                 r"\bpaid\s+(?:this|the)\s+payee\s+before|\bpayee\b.*\b(?:paid|sent)\b.*\bbefore\b|\bfirst[\s-]time\s+payee", s):
        return "counterparty.is_new"
    if re.search(r"\bbalance\b|\bcould\s+still\s+spend\b|\bavailable\s+(?:to\s+spend|funds|money)\b", s):
        return "account.balance"
    if re.search(r"\bhour\b|\bo'clock\b", s):
        return "txn.hour"
    if re.search(r"\baverage\s+monthly|\bmonthly\s+average|\bmonthly\s+outgoing|\bavg\b", s):
        return "event.customer.avg_monthly_out"
    if re.search(r"\bhome\b|\busual\s+(?:city|district|place|location|area)\b", s):
        if has_value and isinstance(value, str) and not re.search(r"\bmade\b|\bwhere\b", s):
            return "event.customer.home_geo"
        if has_value and isinstance(value, str):
            ctx.guess = True
            return "event.customer.home_geo"
        return "txn.geo_is_home"
    if re.search(r"\bopened\b|\baccount\s+(?:is|was)\s+\S*\s*days?\s+old|\baccount\s+age\b|\baccount\b.*\bold\b|\bdays\s+old\b", s):
        return "event.customer.account_age_days"
    if re.search(r"\blast\s+activ|\binactive\b|\bdormant\b|\bactive\b.*\bdays?\b|\bsince\b.*\bactiv", s):
        return "event.customer.last_active_days"
    if re.search(r"\bage\s+band\b|\baged\b|\bage\b|\byears\s+old\b", s):
        return "event.customer.age_band"
    if re.search(r"\bsegment\b", s):
        return "event.customer.segment"
    if re.search(r"\brail\b|\b(?:sent|made|going|paid)\s+(?:by|over|via|through|on)\s+(?:npsb|beftn|rtgs|internal)\b|\b(?:npsb|beftn|rtgs)\b", s):
        return "event.rail"
    if re.search(r"\bmemo\b|\bnote\b|\bwrote\b|\bwritten\b|\bmessage\b|\bdescription\b|\bfree\s+text\b|\breference\b", s):
        return "event.memo"
    if re.search(r"\bmerchant\b|\bshop\b|\bstore\b|\bsells\b", s):
        if re.search(r"\bcountry\b", s):
            return "event.merchant.country"
        if re.search(r"\bcategor|\bsells\b|\bkind\b|\btype\b|\bbusiness\b", s):
            return "event.merchant.category"
        return "event.merchant.id"
    if re.search(r"\bentry\s+mode\b|\bonline\b|\bpoint\s+of\s+sale\b|\bin\s+person\b|\bhow\s+the\s+card\s+was\s+used\b", s):
        return "event.entry_mode"
    if re.search(r"\bbill(?:er)?\b", s) and re.search(r"\bcategor|\bkind\b|\btype\b|\bfor\b|\bbiller\b", s):
        return "event.biller_category"
    if re.search(r"\bagent\b", s):
        return "event.agent_id"
    if re.search(r"\bsalary\b|\bpaid\s+the\s+salary\b|\bemployer\b", s):
        return "event.source"
    if re.search(r"\bremittance\b|\bsource\s+country\b|\bcame\s+from\b", s):
        return "event.source_country"
    if re.search(r"\bverdict\b", s):
        return "event.verdict"
    if re.search(r"\breset\s+method\b|\bmethod\b", s):
        return "event.method"
    if re.search(r"\bold\s+device\b|\bprevious\s+device\b", s):
        return "event.old_device_id"
    if re.search(r"\bnew\s+device\b", s):
        return "event.new_device_id"
    if re.search(r"\bpayee|\bcounterparty|\brecipient|\breceiv", s):
        if re.search(r"\bbank\b", s):
            return "event.counterparty.bank"
        if re.search(r"\bname\b|\bcalled\b|\bnamed\b", s):
            return "event.counterparty.name"
        if re.search(r"\baccount\b", s):
            return "event.counterparty.account_id"
    if re.search(r"\bbeneficiary\b", s):
        if re.search(r"\bbank\b", s):
            return "event.beneficiary.bank"
        if re.search(r"\bname\b", s):
            return "event.beneficiary.name"
        return "event.beneficiary.account_id"
    if re.search(r"\bcard\b", s) and has_value and isinstance(value, str):
        return "event.card_id"
    if re.search(r"\bdevice\b", s):
        return "event.device_id"
    if re.search(r"\b(?:geo|city|district|place|location|town|area)\b|\bmade\s+(?:in|from)\b|\bfrom\b", s) and \
            (not has_value or isinstance(value, (str, list))):
        return "event.geo"
    if re.search(r"\bsuccess|\bsucceeded\b|\bworked\b", s):
        return "event.success"
    if re.search(r"\bcustomer\s+(?:id|identifier)\b|\bcustomer\s+is\b", s) and has_value and isinstance(value, str):
        return "event.customer.id"
    if re.search(r"\b(?:elderly|students?|salaried|business|expat|general)\b", s) and \
            re.search(r"\bcustomers?\b|\bclient\b|\bis\b|\bperson\b", s):
        return "event.customer.segment"
    if re.search(r"\baccount\b", s) and has_value and isinstance(value, str):
        return "event.account_id"
    if re.search(r"\bevent\s+type\b|\btype\s+of\s+event\b|\bkind\s+of\s+event\b", s) or \
            (kinds and not re.search(r"\bamount\b", s) and (has_value is False or isinstance(value, (str, list)))):
        return "event.type"
    if re.search(r"\bthe\s+amount\b", s) and not re.search(r"\bmonthly\b", s):
        return "event.amount"
    if re.search(r"\bamount\b|\btaka\b|\bfor\b|\bsends?\b|\bworth\b|\bpays?\b", s + " " + unit) and \
            (not has_value or isinstance(value, int) or isinstance(value, list)):
        return "event.amount"
    ctx.guess = True
    return "undefined.unknown"


def _fix_event_type(cond):
    """'it's a transfer' style leaves -> event.type with the type keyword(s)."""
    if not isinstance(cond, dict):
        return cond
    for k in ("all", "any"):
        if k in cond:
            return {k: [_fix_event_type(c) for c in cond[k]]}
    if "not" in cond:
        return {"not": _fix_event_type(cond["not"])}
    return cond


def _type_leaf(leaf, raw):
    return leaf


# --------------------------------------------------------------------------
# Public API
# --------------------------------------------------------------------------
def parse_rule(text):
    ctx = Ctx()
    t = _norm_text(text)
    t = _protect_quotes(t, ctx)
    t = t.lower()
    t = re.sub(r"\s+", " ", t)
    decision, reason, freeze, stop, reasons = _outcome(t)
    cond_txt = _strip_outcome(t, reasons)
    if not cond_txt:
        raise ParseError("no condition text")
    pre = _preprocess(" " + cond_txt + " ", ctx)
    pre = _event_type_leaves(pre, ctx)
    toks = _tokens(pre)
    p = _P(toks, ctx)
    when = p.seq()
    if not p.at_end():
        ctx.guess = True
    if decision != "DECLINE":
        freeze = False
    return ({"when": when, "decision": decision, "reason": reason, "freeze": freeze, "stop": stop},
            not ctx.guess)


TYPE_OF = {"TRANSFER": "TRANSFER", "MFS_CASHOUT": "MFS_CASHOUT", "CARD_TXN": "CARD_TXN", "BILL_PAY": "BILL_PAY",
           "LOGIN": "LOGIN", "DEVICE_CHANGE": "DEVICE_CHANGE", "SIM_SWAP": "SIM_SWAP",
           "PASSWORD_RESET": "PASSWORD_RESET", "BENEFICIARY_ADD": "BENEFICIARY_ADD",
           "SALARY_CREDIT": "SALARY_CREDIT", "REMITTANCE_IN": "REMITTANCE_IN", "ANALYST_VERDICT": "ANALYST_VERDICT"}


def _event_type_leaves(t, ctx):
    """'it's a transfer' / 'the event is a card payment _or_ a bill payment' -> explicit list leaf.

    Only when the clause is about the event itself: "it is/it's/this is/the event is"
    directly followed by a kind (list) and nothing else in that clause. A phrase like
    "it's a transfer to a payee they have never paid before" is the is_new fact alone
    (Rule Language §1.7 example), so 'to a payee' blocks this.
    """
    kind_alt = KW_ALT
    pat = re.compile(r"\b(?P<intro>it\s+is|it's|this\s+is|the\s+event\s+is|the\s+payment\s+is|the\s+event\s+type\s+is)\s+(?P<neg>not\s+)?"
                     r"(?P<kinds>(?:(?:an?|the)\s+)?(?:%s)(?:\s+_or_\s+(?:(?:an?|the)\s+)?(?:%s))*)"
                     r"(?=\s*(?:,|;|\.|\band\b|\bor\b|$))" % (kind_alt, kind_alt))

    def rep(m):
        ks = []
        for part in m.group("kinds").split("_or_"):
            part = part.strip()
            part = re.sub(r"^(?:an?|the)\s+", "", part)
            for p_, k in KIND_WORDS:
                if re.fullmatch(p_, part):
                    if k == "OUT4":
                        ks.extend(OUT4)
                    else:
                        ks.append(k)
                    break
        if not ks:
            return m.group(0)
        ctx.lists.append(ks)
        if len(ks) == 1:
            ctx.quotes.append(ks[0])
            return " event type %s qq%dqq " % ("is not equal to" if m.group("neg") else "is", len(ctx.quotes) - 1)
        return " event type %s ll%d " % ("opnotin_" if m.group("neg") else "opin_", len(ctx.lists) - 1)
    return pat.sub(rep, t)
