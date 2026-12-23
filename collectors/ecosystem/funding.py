"""
Funding and Institutional Support Collector
(CASS Report Sections 4.2.8 Financial Sustainability and
 4.2.9 Institutional & Organizational Support)

Both sections rest on the same two questions — who pays for this work, and
which organizations do the contributors belong to — so they share one collector
and one pass over the contributor list rather than fetching it twice.

Collected:
  4.2.8  Enhanced Funding Documentation Analysis  : FUNDING.yml, funding.json,
                                                    grant/award numbers and funding
                                                    acknowledgments in the README and
                                                    root NOTICE/ACKNOWLEDGMENTS/FUNDING/COPYRIGHT files
         Institutional Affiliation Tracking       : contributor `company` fields
         Corporate Sponsorship Detection          : funding platforms, org ownership
         Funding Portfolio Analysis               : count of distinct sources
  4.2.9  Institutional Support Tracking           : distinct organizations backing
                                                    the top contributors

Not collected: NIH R50 award tracking (needs the NIH RePORTER API), RSE position
detection, career development indicators and institutional policy analysis — the
report itself notes these need LinkedIn or institutional directory data.
"""

import asyncio
import logging
import re
import unicodedata
from typing import Any, Dict, List, Optional, Tuple

import httpx
import yaml

from collectors.common import (
    _VENDORED_DIR, COLLECTION_GAP, RepoTree, RetryingTransport, excerpt, get_threshold,
    readme_source,
)
from forge.interface import Forge

logger = logging.getLogger(__name__)

_FUNDING_FILES = [
    ".github/FUNDING.yml", ".github/FUNDING.yaml", "FUNDING.yml", "funding.json",
]

# Award-number shapes, as (pattern, kind). Drawn from how funders' award
# numbers are actually written in project READMEs (US, EU, UK, Germany,
# France, Canada, Japan, Australia, China, Switzerland, Wellcome), and kept
# narrow: a looser pattern matches version strings and issue numbers.
# Patterns with a capture group take the award from context ("... grant
# agreement No 101095998"); the value is the group. Specific formats come
# before the generic contextual one so an award keeps its funder's kind.
# (?-i:...) marks prefixes that are also ordinary words in lower case.
_GRANT_PATTERNS = [
    # PNNL's is written both DE-AC05-76RL01830 and DE-AC05-76RL0-1830.
    (r"\bDE-[A-Z]{2}\d{2}-?\d{2}[A-Z]{2}\d(?:-?\d){4}\b", "DOE contract"),
    # DE-NA numbers are NNSA's; kept apart so an NNSA acknowledgment beside
    # one (e.g. a lab's operating-contract statement) isn't a second source.
    (r"\bDE-NA-?\d{7}\b", "NNSA contract"),
    # Written both as DE-SC0021354 and DE-SC-0021354.
    (r"\bDE-(?:AC|SC|EE|NA)-?\d{2}-?\d*[A-Z]*(?:-?\d)*\b", "DOE award"),
    (r"\b(?:NSF|OAC|ACI|SI2|CSSI|CCF|CNS|IIS|DMS|DMR|AST|PHY|CHE|EAR|OCE|AGS|ECCS|CBET"
     r"|CMMI|DBI|DEB|IOS|MCB|OPP|SES|BCS|DUE|DRL|OIA)[- ]\d{6,7}\b", "NSF award"),
    # NIH activity code + institute + serial: R01GM123456, U19-AI135995.
    (r"(?-i:\b[RUPKFTS]\d{2}-?[A-Z]{2}\d{6}\b)", "NIH award"),
    (r"(?-i:\b(?:FA|HR|N0|W9|W31)\d{3,4}-\d{2}-[A-Z]-\d{4}\b)", "DoD contract"),
    (r"(?-i:\b(?:EP|ST|NE|MR|BB|ES|AH)/[A-Z]\d{6}/\d\b)", "UKRI award"),
    (r"\bANR-\d{2}-[A-Z0-9]{2,5}-\d{4}(?:-\d{2})?\b", "ANR award"),
    (r"(?-i:\b(?:RGPIN|RGPAS|DGECR|ALLRP|CRDPJ|STPGP)-\d{4}-\d{4,5}\b)", "NSERC award"),
    (r"(?-i:\bJP\d{2}[A-Z]{1,2}\d{4,5}\b)", "JSPS KAKENHI grant"),
    (r"(?:KAKENHI|JSPS)[^.;\n]{0,60}?\b(\d{2}[A-Z]{1,2}\d{4,5})\b", "JSPS KAKENHI grant"),
    (r"(?-i:\bJPMJ[A-Z]{2}\d{2}[A-Z0-9]{2}\b)", "JST grant"),
    (r"(?-i:\b(?:DP|DE|FT|FL|LP|IC|CE|LE|IH|IN)\d{9}\b)", "ARC grant"),
    (r"(?-i:\b(?:EXC|SFB|TRR|GRK)[- ]?\d{3,4}(?:/\d)?\b)", "DFG grant"),
    (r"(?:DFG|Deutsche Forschungsgemeinschaft|German Research Foundation)[^.;\n]{0,100}?"
     r"project[- ]?(?:number|no\.?|id)\s*:?\s*(\d{6,9})\b", "DFG grant"),
    (r"\b\d{6}/Z/\d{2}/Z\b", "Wellcome grant"),
    (r"(?:National Natural Science Foundation of China|NSFC)[^.;\n]{0,80}?"
     r"(?:No\.?|numbers?|grants?)\s*:?\s*(\d{8})\b", "NSFC grant"),
    (r"(?:Swiss National Science Foundation|SNSF|SNF)[^.;\n]{0,80}?"
     r"(?:No\.?|numbers?|grants?)\s*:?\s*(\d{6}(?:_\d{6})?)\b", "SNSF grant"),
    (r"grant agreements?\s*(?:No\.?|n[°o]\.?|nr\.?|number|#)?\s*:?\s*(\d{6,9})\b", "EU grant"),
    # Any other award given by number in context.
    (r"\b(?:grant|award|contract|project)\s+(?:agreement\s+)?(?:No\.?|n[°o]\.?|nr\.?|number|#)"
     r"\s*:?\s*([A-Z0-9][A-Z0-9/_.-]*\d{5,}[A-Z0-9/_.-]*)", "grant number"),
]

# Which funder an award-number kind belongs to, so an acknowledgment naming
# the same funder isn't counted as a second funding source.
_GRANT_AGENCY = {
    "DOE contract": "DOE", "DOE award": "DOE", "NNSA contract": "NNSA",
    "NSF award": "NSF", "NIH award": "NIH",
    "DoD contract": "DoD", "UKRI award": "UKRI", "ANR award": "ANR", "NSERC award": "NSERC",
    "JSPS KAKENHI grant": "JSPS", "JST grant": "JST", "ARC grant": "Australian Research Council",
    "DFG grant": "DFG", "Wellcome grant": "Wellcome", "NSFC grant": "NSFC",
    "SNSF grant": "SNSF", "EU grant": "European Commission",
}

# Root files where projects acknowledge funding besides the README. Federal
# lab codes usually carry it in NOTICE: AMReX's says "developed under funding
# from the U.S. Department of Energy", with no award number anywhere.
# LICENSE and COPYING count too: Berkeley Lab's license text carries "This
# Software was developed under funding from the U.S. Department of Energy".
_ACKNOWLEDGMENT_FILE = (r"^(?:notice|acknowledge?ments?|funding|copyright|licen[cs]es?|copying)"
                        r"(?:\.(?:md|txt|rst))?$")
# Documentation pages that commonly carry the funding statement: the docs
# landing page and any acknowledgments page, in the project's own top-level
# doc tree. Built output (_build/, _sources/) is skipped. Funding and
# acknowledgments pages are read first, then the shallowest index pages: a
# deep doc/miscellaneous/funding.md must not lose its place to
# every section's index.md.
_DOC_FUNDING_FILE = (r"^(?:src/)?(?:docs?|documentation|sphinx)/(?:[^/]+/)*"
                     r"(?:index|acknowledge?ments?|funding)\.(?:md|rst|txt)$")
_DOC_BUILD_DIR = re.compile(r"(?:^|/)(?:_build|_sources|build|html)/")
_DOC_INDEX_PAGE = re.compile(r"(?:^|/)index\.\w+$")
_MAX_DOC_FUNDING_FILES = 3

# Funding agencies an acknowledgment can name, as (agency, pattern).
_AGENCIES = [
    ("DOE", r"(?:US |United States )?Department of Energy|\bDOE\b|Office of Science|Exascale Computing Project"
            r"|\bSciDAC\b"),
    ("NSF", r"National Science Foundation|\bNSF\b"),
    ("NIH", r"National Institutes? of Health|\bNIH\b"),
    ("NASA", r"\bNASA\b|National Aeronautics and Space Administration"),
    ("DoD", r"Department of Defense|\bDoD\b|\bDARPA\b|Office of Naval Research|Army Research|Air Force"),
    ("NNSA", r"National Nuclear Security Administration|\bNNSA\b"),
    ("European Commission", r"European (?:Commission|Research Council|Union)|Horizon (?:2020|Europe)|\bERC\b|\bEuroHPC\b"),
    ("DFG", r"Deutsche Forschungsgemeinschaft|German Research Foundation|\bDFG\b"),
    ("BMBF", r"\bBMBF\b|Federal Ministry of Education and Research"),
    ("UKRI", r"\bUKRI\b|UK Research and Innovation|\b(?:EPSRC|BBSRC|STFC|NERC|ESRC|AHRC)\b"
             r"|Engineering and Physical Sciences Research Council|Innovate UK"),
    ("ANR", r"Agence Nationale de la Recherche|French National Research Agency|\bANR\b"),
    ("SNSF", r"Swiss National Science Foundation|\bSNSF\b"),
    ("NWO", r"\bNWO\b|Dutch Research Council|Netherlands Organisation for Scientific Research"),
    ("NSERC", r"\bNSERC\b|Natural Sciences and Engineering Research Council"),
    ("JSPS", r"\bJSPS\b|KAKENHI|Japan Society for the Promotion of Science"),
    ("JST", r"Japan Science and Technology Agency|\bJST\b"),
    ("Australian Research Council", r"Australian Research Council"),
    ("NSFC", r"National Natural Science Foundation of China|\bNSFC\b"),
    ("Wellcome", r"\bWellcome(?: Trust)?\b"),
]
# An agency counts only inside a funding sentence, not wherever it's named:
# "deployed on DOE HPC systems" or "supports ECP applications" isn't funding.
# `supports` is excluded by the word boundary after `support(ed)`.
_FUNDING_VERB = r"\b(?:fund(?:ed|ing)?|support(?:ed)?|sponsor(?:ed|ship)?|grants?|awards?|financed)\b"
_SENTENCE_WINDOW = 160
# Funding programs whose name alone says who pays: "developed within two DOE
# SciDAC programs" (in a README) has no funding verb but is DOE funding.
# The sentence naming one is read as a funding sentence.
_FUNDING_PROGRAM = re.compile(r"\bSciDAC\b", re.IGNORECASE)
_FUNDING_TOPIC = r"(?:acknowledge?ments?|funding|financial support|sponsors?)\b"
# Markdown ATX headings, and underlined (Setext / reStructuredText) ones.
_FUNDING_HEADING = re.compile(
    rf"^\s{{0,3}}#{{1,6}}\s+{_FUNDING_TOPIC}.*$"
    rf"|^[ \t]*{_FUNDING_TOPIC}[^\n]*\n[ \t]*([=\-~^*#])\1{{2,}}[ \t]*$", re.I | re.M)
# A blank line, or a Markdown heading line, ends a paragraph.
_PARAGRAPH_BREAK = re.compile(r"\n[ \t]*\n|\n(?=\s{0,3}#{1,6}\s)")
_NEXT_HEADING = re.compile(r"^\s{0,3}#{1,6}\s|^[^\n]+\n[ \t]*([=\-~^*#])\1{2,}[ \t]*$", re.M)

def _grant_evidence(grant: Dict[str, Any]) -> Dict[str, Any]:
    """A grant as a report evidence item: what was found, where, and for an
    acknowledgment the text that named the funder."""
    if grant["kind"] == "acknowledgment":
        item = {"text": f"{grant['value']} named as a funder", "quote": grant.get("excerpt")}
    else:
        item = {"text": f"{grant['value']} ({grant['kind']})"}
    item.update(path=grant.get("source"), url=grant.get("url"))
    return item


# Contributors sampled for affiliation. The GitHub Users API is one call each,
# so this is capped; top contributors carry most of the signal anyway.
_AFFILIATION_SAMPLE = 25
# Extra contributors listed so bots dropped from the top still leave a full
# sample of people.
_BOT_HEADROOM = 10

# Coding-agent and AI co-author accounts. They have no [bot] suffix and are
# typed "User", yet `claude`'s company (@anthropics) is not an organization
# backing the project's people.
_AI_ACCOUNTS = {
    "claude", "copilot", "copilot-swe-agent", "devin-ai-integration", "openhands-agent",
    "cursoragent", "chatgpt-codex-connector", "codex", "gemini-code-assist", "sweep-ai",
}


def _is_bot_account(login: str, profile: Optional[Dict[str, Any]] = None) -> bool:
    login = login.lower()
    return (login.endswith("[bot]") or login.endswith("-bot") or login in _AI_ACCOUNTS
            or (profile or {}).get("type") == "Bot")


# Company strings that say nothing about institutional backing.
_NOISE_AFFILIATIONS = {
    "", "-", "none", "n/a", "freelance", "independent", "self", "self-employed",
    "personal", "retired", "student", "home", "me", "mr.", "ms.", "mrs.", "dr.",
}
# A former employer isn't backing anyone's current work.
_FORMER_EMPLOYER = re.compile(r"^(?:previously|formerly|ex-|former\s)", re.IGNORECASE)
# Corporate-form words: alone, a comma split them off their company ("Kitware,
# Inc."); at the end of a name they are spelling, not identity.
_CORPORATE_SUFFIX = r"(?:inc|incorporated|corp|corporation|co|llc|ltd|limited|gmbh|sarl|plc|ag|sa)"
# Place names a comma split off: "St. John's University, MN".
_PLACE_SUFFIX = {"us", "usa", "uk", "al", "ak", "az", "ar", "ca", "co", "ct", "de", "fl", "ga",
                 "hi", "id", "il", "in", "ia", "ks", "ky", "la", "me", "md", "ma", "mi", "mn",
                 "ms", "mo", "mt", "ne", "nv", "nh", "nj", "nm", "ny", "nc", "nd", "oh", "ok",
                 "or", "pa", "ri", "sc", "sd", "tn", "tx", "ut", "vt", "va", "wa", "wv", "wi",
                 "wy", "dc"}

# The name an organization is shown by, and the generic _canonical_org keys
# of the other names it goes by. Generic folding handles case, punctuation,
# corporate suffixes and Lab/Laboratory/Labs; this covers acronyms, former
# names and parent companies.
_ORG_ALIASES = {
    "Oak Ridge National Laboratory": ["ornl", "oakridgenationallab", "utbattelle"],
    "Lawrence Livermore National Laboratory": ["llnl", "lawrencelivermorenationallab"],
    "Lawrence Berkeley National Laboratory": [
        "lbnl", "lbl", "lawrenceberkeleynationallab", "lawrenceberkeleylab", "berkeleylab"],
    "Sandia National Laboratories": ["snl", "sandia", "sandianationallab", "sandialabs"],
    "Argonne National Laboratory": ["anl", "argonne", "argonnenationallab"],
    "Los Alamos National Laboratory": ["lanl", "losalamosnationallab"],
    "Pacific Northwest National Laboratory": ["pnnl", "pacificnorthwestnationallab"],
    "Brookhaven National Laboratory": ["bnl", "brookhavennationallab"],
    "NVIDIA": ["nvidia", "nvidiaresearch"],
    "Amazon Web Services": ["aws", "amazon", "amazonwebservices", "amazoncom", "awslabs"],
    "AMD": ["amd", "advancedmicrodevices"],
    "Meta": ["meta", "facebook", "metaplatforms"],
    "Intel": ["intel"],
    "Hewlett Packard Enterprise": ["hpe", "hewlettpackardenterprise"],
    "Massachusetts Institute of Technology": ["mit", "massachusettsinstituteoftechnology"],
    "Rensselaer Polytechnic Institute": ["rpi", "rensselaerpolytechnicinstitute"],
    "Georgia Institute of Technology": ["georgiatech", "georgiainstituteoftechnology"],
    "University of Tennessee": ["utk", "universityoftennessee", "universityoftennesseeknoxville"],
    "Innovative Computing Laboratory": ["icl", "innovativecomputinglab"],
    "Delft University of Technology": ["tudelft", "delftuniversityoftechnology"],
    "Technical University of Munich": [
        "tum", "technicaluniversityofmunich", "technischeuniversitatmunchen"],
}
# Every alias folds onto the organization's first-listed key.
_ORG_ALIAS_KEY = {key: keys[0] for keys in _ORG_ALIASES.values() for key in keys}
_ORG_ALIAS = {keys[0]: name for name, keys in _ORG_ALIASES.items()}


def _affiliation_unmeasured(forge_name: str) -> Dict[str, Any]:
    """Row fields for an affiliation row the forge can't measure: shown
    with its reason, unmarked, and left out of the score."""
    return {
        "value": f"Not measured: {forge_name} lists contributors by commit-author "
                 "name, with no profile giving an organization",
        "detail": None, "passing": False, "not_collected": True, "unmeasured": True,
    }


def _funding_json_channels(data: Dict) -> List[str]:
    """The funding channels a funding.json (fundingjson.org) declares, by
    their guid. Its top-level keys (version, entity, projects, funding)
    are the format's structure, not funding platforms."""
    funding = data.get("funding")
    channels = funding.get("channels") if isinstance(funding, dict) else None
    if not isinstance(channels, list):
        return []
    names = []
    for channel in channels:
        if isinstance(channel, dict):
            name = channel.get("guid") or channel.get("type")
            if isinstance(name, str) and name.strip():
                names.append(name.strip())
    return names


class FundingCollector:
    """Collects funding and institutional-affiliation signals (4.2.8 and 4.2.9)."""

    def __init__(self, forge: Forge):
        self.forge = forge

    async def collect(self, package: Dict[str, Any]) -> Dict[str, Any]:
        repo_name = package.get("name", "Unknown")
        ref = self.forge.extract_ref(package.get("repo_url", ""))
        if not ref:
            logger.error(f"Could not extract a repo reference from {package.get('repo_url')}")
            return self._empty_result(repo_name)

        logger.info(f"Collecting funding and institutional metrics for {repo_name}")

        async with httpx.AsyncClient(timeout=30.0, transport=RetryingTransport()) as client:
            tree = await RepoTree.fetch(client, self.forge, ref)
            results = await asyncio.gather(
                self._find_funding_files(client, ref, tree),
                self._find_grant_references(client, ref, tree),
                self._get_affiliations(client, ref),
                self._get_owner_type(client, ref),
                return_exceptions=True,
            )

        if isinstance(results[0], Exception):
            logger.warning(f"COLLECTION-GAP category=funding_files reason=exception:{results[0]!r}")
            funding_files = {"found": [], "platforms": [], "not_collected": True}
        else:
            funding_files = results[0]

        if isinstance(results[1], Exception):
            logger.warning(f"COLLECTION-GAP category=grants reason=exception:{results[1]!r}")
            grants, grants_gap, grants_read = [], True, []
        else:
            grants, grants_gap, grants_read = results[1]

        if isinstance(results[2], Exception):
            logger.warning(f"COLLECTION-GAP category=affiliations reason=exception:{results[2]!r}")
            affiliations = {"organizations": [], "sampled": 0, "with_affiliation": 0, "gap": True}
        else:
            affiliations = results[2]

        if isinstance(results[3], Exception):
            logger.warning(f"COLLECTION-GAP category=owner_type reason=exception:{results[3]!r}")
            owner_type, owner_type_gap = None, True
        else:
            owner_type, owner_type_gap = results[3]

        return {
            "package_name": repo_name,
            "repository": ref,
            "timestamp": self.forge.get_timestamp(),
            "funding_files": funding_files,
            "grants": grants,
            "affiliations": affiliations,
            "owner_type": owner_type,
            "overall_score": self._calculate_score(
                funding_files, grants, affiliations, owner_type, grants_gap, owner_type_gap,
                grants_read,
            ),
        }

    # ------------------------------------------------------------------ fetch

    async def _find_funding_files(
        self, client: httpx.AsyncClient, ref: str, tree
    ) -> Dict[str, Any]:
        """Locate funding manifests and read the platforms they declare.

        Presence is resolved against a RepoTree (case-insensitive), rather
        than probed one literal path at a time -- see METRIC_BLIND_SPOTS.md
        class F1.
        """
        found, platforms = [], []
        saw_gap = tree is COLLECTION_GAP
        for path in ([] if saw_gap else _FUNDING_FILES):
            real_path = tree.match([path])
            if not real_path:
                continue
            found.append({"path": real_path, "url": tree.match_url([path])})
            plats, plat_gap = await self._read_funding_platforms(client, ref, real_path)
            platforms.extend(plats)
            saw_gap = saw_gap or plat_gap
        # Preserve first-seen order while removing duplicates across files.
        result = {"found": found, "platforms": list(dict.fromkeys(platforms))}
        # A gap that never turned up a file isn't a confirmed "no funding
        # docs" -- a found file (and whatever platforms it named) is real
        # regardless of gaps elsewhere.
        if not found and saw_gap:
            result["not_collected"] = True
        return result

    async def _read_funding_platforms(
        self, client: httpx.AsyncClient, ref: str, path: str
    ) -> tuple:
        """Parse a FUNDING.yml into the list of platforms it names.

        Returns (platforms, saw_gap).
        """
        content = await self.forge.file_content(client, ref, path)
        if content is COLLECTION_GAP:
            return [], True
        if not content:
            return [], False
        try:
            parsed = yaml.safe_load(content)
        except Exception as e:
            logger.debug(f"Could not parse {path}: {e}")
            return [], False
        if not isinstance(parsed, dict):
            return [], False
        if path.lower().endswith(".json"):
            return _funding_json_channels(parsed), False
        # Keys with a falsy value are commented-out placeholders, not real sponsors.
        return [k for k, v in parsed.items() if v], False

    async def _find_grant_references(
        self, client: httpx.AsyncClient, ref: str, tree=None
    ) -> tuple:
        """Award numbers and agency funding acknowledgments in the README,
        root NOTICE / ACKNOWLEDGMENTS / FUNDING files, and the docs landing
        and acknowledgments pages.

        Returns (grants, saw_gap, read). Each grant is {"value", "kind",
        "source", "url"}, plus "excerpt" for an acknowledgment; kind is an
        award-number kind or "acknowledgment" (agency named in a funding
        sentence, no number). `read` lists the files searched, as
        {"path", "url"}, so a report can say where nothing was found.
        """
        texts, read, saw_gap = [], [], False
        text = await self.forge.readme(client, ref)
        if text is COLLECTION_GAP:
            saw_gap = True
        elif text is not None:
            texts.append((readme_source(tree), text))

        if tree is COLLECTION_GAP:
            saw_gap = True
        elif tree is not None:
            doc_pages = sorted(
                (p for p in tree.find(_DOC_FUNDING_FILE)
                 if not _VENDORED_DIR.search(p) and not _DOC_BUILD_DIR.search(p)),
                key=lambda p: (bool(_DOC_INDEX_PAGE.search(p)), p.count("/"), p),
            )[:_MAX_DOC_FUNDING_FILES]
            for path in [p for p in tree.find(_ACKNOWLEDGMENT_FILE) if "/" not in p] + doc_pages:
                text = await self.forge.file_content(client, ref, path)
                if text is COLLECTION_GAP:
                    saw_gap = True
                elif text is not None:
                    texts.append(({"path": path, "url": tree.match_url([path])}, text))

        seen, grants = set(), []
        for source, text in texts:
            read.append(source)
            for pattern, kind in _GRANT_PATTERNS:
                for match in re.findall(pattern, text, flags=re.IGNORECASE):
                    value = match.strip().rstrip(".,;:)")
                    key = re.sub(r"[-\s]", "", value.lower())
                    if key not in seen:
                        seen.add(key)
                        grants.append({"value": value, "kind": kind,
                                       "source": source["path"], "url": source["url"]})
        # Per file, so each acknowledgment keeps the file it was found in.
        for source, text in texts:
            for agency, quote in self._agency_mentions(text):
                if agency not in seen:
                    seen.add(agency)
                    grants.append({"value": agency, "kind": "acknowledgment", "excerpt": quote,
                                   "source": source["path"], "url": source["url"]})
        return grants, saw_gap, read

    @classmethod
    def _acknowledged_agencies(cls, text: str) -> List[str]:
        """Agencies named in a funding context, in first-seen order."""
        return [agency for agency, _ in cls._agency_mentions(text)]

    @staticmethod
    def _agency_mentions(text: str) -> List[Tuple[str, str]]:
        """Agencies named near a funding verb, or anywhere in a section headed
        Acknowledgments / Funding (often a bare list of funders), in
        first-seen order, each with the text that named it."""
        # (heading or None, window)
        windows: List[Tuple[Optional[str], str]] = []
        for m in _FUNDING_HEADING.finditer(text):
            rest = text[m.end():].lstrip("\n")
            nxt = _NEXT_HEADING.search(rest)
            # The match can start with the blank line before the heading.
            heading = m.group(0).strip().splitlines()[0].lstrip("#").strip()
            windows.append((heading, rest[:nxt.start()] if nxt else rest[:2000]))
        # A funding sentence never runs past its paragraph: without this bound
        # "Plotfile format supported by ... ## Installation ... deployed on
        # DOE HPC systems" (AMReX's README) read as DOE support.
        for paragraph in _PARAGRAPH_BREAK.split(text):
            # "U.S." would otherwise read as sentence ends inside the window.
            flat = re.sub(r"\bU\.\s?S\.", "US", re.sub(r"\s+", " ", paragraph))
            for verb in re.finditer(_FUNDING_VERB, flat, re.IGNORECASE):
                windows.append((None, flat[verb.start(): verb.end() + _SENTENCE_WINDOW].split(". ")[0]))
            for program in _FUNDING_PROGRAM.finditer(flat):
                start = flat.rfind(". ", 0, program.start()) + 1
                end = flat.find(". ", program.end())
                windows.append((None, flat[start: end if end >= 0 else None].strip()))
        found: Dict[str, str] = {}
        for heading, window in windows:
            for agency, pattern in _AGENCIES:
                if agency in found:
                    continue
                m = re.search(pattern, window, re.IGNORECASE)
                if m:
                    found[agency] = excerpt(window, m, heading)
        return list(found.items())

    async def _get_affiliations(
        self, client: httpx.AsyncClient, ref: str
    ) -> Dict[str, Any]:
        """Organizations declared by the project's most active contributors.

        Bots and AI coding agents are left out of the sample: their profile's
        company is the vendor's, not an institution backing the project.
        A forge whose contributors carry no profile affiliation (GitLab)
        gives an "unmeasured" result instead.
        """
        if not self.forge.PROFILE_AFFILIATION:
            return {"organizations": [], "sampled": 0, "with_affiliation": 0,
                    "gap": False, "unmeasured": True}
        contributors = await self.forge.contributors(
            client, ref, per_page=_AFFILIATION_SAMPLE + _BOT_HEADROOM)
        if contributors is COLLECTION_GAP:
            return {"organizations": [], "sampled": 0, "with_affiliation": 0, "gap": True}
        logins = [c["identity"] for c in (contributors or [])
                  if c.get("identity") and not _is_bot_account(c["identity"])]
        logins = logins[:_AFFILIATION_SAMPLE]

        async def profile_of(login: str):
            data = await self.forge.user(client, login)
            return data if data is COLLECTION_GAP else (data or {})

        results = await asyncio.gather(*[profile_of(l) for l in logins])

        # Group by canonical key so "The HDF Group", "HDFGroup" and "The HDFgroup"
        # count as one organization rather than inflating the diversity figure.
        counts: Dict[str, int] = {}
        display: Dict[str, str] = {}
        sampled = with_affiliation = 0
        gapped = 0
        for login, profile in zip(logins, results):
            if profile is COLLECTION_GAP:
                gapped += 1
                continue
            if _is_bot_account(login, profile):
                continue
            sampled += 1
            # One person counts once per organization, however many ways
            # they wrote it ("Lawrence Livermore National Laboratory, @LLNL").
            orgs: Dict[str, str] = {}
            for org in self._normalize_companies(profile.get("company") or ""):
                key = self._canonical_org(org)
                if key:
                    orgs.setdefault(key, org)
            for key, org in orgs.items():
                counts[key] = counts.get(key, 0) + 1
                # An aliased organization shows its full name; otherwise the
                # longest spelling seen wins, since "The HDF Group" is more
                # informative than "HDFGroup".
                if key in _ORG_ALIAS:
                    display[key] = _ORG_ALIAS[key]
                elif key not in display or len(org) > len(display[key]):
                    display[key] = org
            if orgs:
                with_affiliation += 1

        organizations = sorted(counts.items(), key=lambda kv: (-kv[1], display[kv[0]]))
        return {
            "organizations": [
                {"name": display[k], "contributors": c} for k, c in organizations
            ],
            # A contributor whose profile lookup gapped is dropped from the
            # sample -- neither confirmed affiliated nor confirmed not.
            "sampled": sampled,
            "with_affiliation": with_affiliation,
            "gap": gapped > 0,
        }

    @staticmethod
    def _normalize_companies(raw: str) -> List[str]:
        """Split and tidy a GitHub `company` string into organization names.

        The field is free text: "@HDFGroup", "The HDFgroup, CGNS", "Kitware,
        Inc.", "Senior R&D Engineer @ Kitware", "ORNL @ornladios @QMCPACK",
        "ParaTools, Inc; St. John's University, MN; HPE". Commas, semicolons
        and bars separate employers; "role @ Org" names Org; @-handles after
        a name are GitHub organizations the person belongs to (projects,
        mostly), not further employers.
        """
        names: List[str] = []
        for part in re.split(r"[,;|]", raw):
            part = part.strip()
            if " @ " in part:
                part = part.rsplit(" @ ", 1)[1].strip()
            # "Name @org1 @org2" -> "Name"; "@org1 @org2" -> "org1".
            tokens = re.split(r"\s+(?=@)", part)
            part = tokens[0].lstrip("@").strip()
            low = part.lower()
            if (low in _NOISE_AFFILIATIONS or not re.search(r"[^\W_]", part)
                    or _FORMER_EMPLOYER.match(part)
                    or re.fullmatch(_CORPORATE_SUFFIX + r"\.?", low)
                    or (names and low in _PLACE_SUFFIX)):
                continue
            names.append(part)
        return names

    @staticmethod
    def _canonical_org(name: str) -> str:
        """Fold spelling variants of one organization onto a single key.

        Case, accents, spacing, punctuation, a leading article, a trailing
        corporate form (Inc, Corp, LLC) and Lab vs Laboratory are all noise
        in the free-text `company` field; "The HDF Group" and "HDFGroup" are
        the same employer and must not read as two. Known acronyms and
        former names (ORNL, Facebook) then map through _ORG_ALIAS.
        """
        key = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode().lower()
        key = re.sub(r"\([^)]*\)", " ", key).replace("&", " and ")
        key = re.sub(r"^\s*the\s+", "", key)
        key = re.sub(r"\blab(?:oratory|oratories|s)\b", "lab", key)
        words = re.findall(r"[a-z0-9]+", key)
        while len(words) > 1 and re.fullmatch(_CORPORATE_SUFFIX, words[-1]):
            words.pop()
        key = "".join(words)
        return _ORG_ALIAS_KEY.get(key, key)

    async def _get_owner_type(self, client: httpx.AsyncClient, ref: str) -> tuple:
        """Whether the repository sits under an organization (a GitLab
        group) or a personal account: "Organization", "User" or None.

        Returns (type_or_None, saw_gap).
        """
        info = await self.forge.repo_info(client, ref)
        if info is COLLECTION_GAP:
            return None, True
        org = (info or {}).get("owner_is_organization")
        if org is None:
            return None, False
        return ("Organization" if org else "User"), False

    # ---------------------------------------------------------------- scoring

    def _calculate_score(
        self, funding_files: Dict, grants: List, affiliations: Dict, owner_type: Optional[str],
        grants_gap: bool = False, owner_type_gap: bool = False,
        grants_read: Optional[List[Dict]] = None,
    ) -> Dict[str, Any]:
        sub: Dict[str, Dict[str, Any]] = {}
        files_gap = funding_files.get("not_collected", False)
        affil_gap = affiliations.get("gap", False)

        files = funding_files.get("found", [])
        doc_parts = []
        if files:
            doc_parts.append(", ".join(f["path"] for f in files))
        awards = [g for g in grants if g["kind"] != "acknowledgment"]
        acknowledged = [g for g in grants if g["kind"] == "acknowledgment"]
        if awards:
            doc_parts.append(f"{len(awards)} award reference(s)")
        if acknowledged:
            doc_parts.append("funding acknowledged: " + ", ".join(g["value"] for g in acknowledged))
        doc_passing = bool(files or grants)
        doc_entry: Dict[str, Any] = {
            "label": "Enhanced Funding Documentation Analysis",
            "value": "; ".join(doc_parts) if doc_parts else "No funding documentation found",
            "detail": ", ".join(g["value"] for g in awards) if awards else None,
            "passing": doc_passing,
        }
        if not doc_passing and (files_gap or grants_gap):
            doc_entry["not_collected"] = True
        doc_entry["evidence"] = {
            "found": [{"path": f["path"], "url": f.get("url")} for f in files]
                     + [_grant_evidence(g) for g in grants],
            "searched": [
                {"text": "Funding files looked for",
                 "paths": [{"path": p} for p in _FUNDING_FILES]},
                {"text": "Files searched for award numbers and funder acknowledgments",
                 "paths": grants_read or []},
            ],
        }
        sub["funding_documentation"] = doc_entry

        orgs = affiliations.get("organizations", [])
        affil_passing = len(orgs) >= get_threshold("ecosystem/financial_sustainability", "Institutional Affiliation Tracking")
        affil_entry: Dict[str, Any] = {
            "label": "Institutional Affiliation Tracking",
            "value": f"{len(orgs)} organizations across "
                     f"{affiliations.get('with_affiliation', 0)}/"
                     f"{affiliations.get('sampled', 0)} top contributors",
            "detail": ", ".join(o["name"] for o in orgs[:5]) if orgs else None,
            "passing": affil_passing,
        }
        if affiliations.get("sampled"):
            # Profiles say where someone works now, not where they worked
            # when they contributed.
            affil_entry["evidence"] = {"searched": [{
                "text": f"The company field of the top {affiliations['sampled']} contributors' "
                        "GitHub profiles, as it reads today: a contributor who has changed "
                        "employers counts for the new one"}]}
        if not affil_passing and affil_gap:
            affil_entry["not_collected"] = True
        if affiliations.get("unmeasured"):
            affil_entry.update(_affiliation_unmeasured(self.forge.display_name))
        sub["institutional_affiliation"] = affil_entry

        platforms = funding_files.get("platforms", [])
        org_owned = owner_type == "Organization"
        corporate_signals = list(platforms)
        if org_owned:
            corporate_signals.append("organization-owned repository")
        corp_passing = bool(corporate_signals)
        corp_entry: Dict[str, Any] = {
            "label": "Corporate Sponsorship Detection",
            "value": ", ".join(corporate_signals) if corporate_signals
                     else "No sponsorship signals found",
            "passing": corp_passing,
        }
        if not corp_passing and (files_gap or owner_type_gap):
            corp_entry["not_collected"] = True
        sub["corporate_sponsorship"] = corp_entry

        # Distinct sources: each declared platform, each award reference, and
        # each acknowledged agency none of those awards already belongs to.
        award_agencies = {_GRANT_AGENCY.get(g["kind"]) for g in awards}
        source_count = len(platforms) + len(awards) + sum(
            1 for g in acknowledged if g["value"] not in award_agencies
        )
        portfolio_passing = source_count >= get_threshold("ecosystem/financial_sustainability", "Funding Portfolio Analysis")
        portfolio_entry: Dict[str, Any] = {
            "label": "Funding Portfolio Analysis",
            "value": f"{source_count} distinct funding source(s)",
            "passing": portfolio_passing,
        }
        if not portfolio_passing and (files_gap or grants_gap):
            portfolio_entry["not_collected"] = True
        portfolio_entry["evidence"] = {"found": (
            [{"text": f"{p} (funding platform)"} for p in platforms]
            + [_grant_evidence(g) for g in awards]
            + [_grant_evidence(g) for g in acknowledged if g["value"] not in award_agencies]
        )}
        sub["funding_portfolio"] = portfolio_entry

        sub["nih_r50"] = {
            "label": "NIH R50 Award Tracking",
            "value": None, "passing": False, "not_collected": True, "not_implemented": True,
        }

        # 4.2.9 shares the affiliation pass.
        support_entry: Dict[str, Any] = {
            "label": "Institutional Support Tracking",
            "value": f"{len(orgs)} distinct organizations backing contributors",
            "detail": ", ".join(f"{o['name']} ({o['contributors']})" for o in orgs[:5])
                      if orgs else None,
            "passing": affil_passing,
        }
        if not affil_passing and affil_gap:
            support_entry["not_collected"] = True
        if affiliations.get("unmeasured"):
            support_entry.update(_affiliation_unmeasured(self.forge.display_name))
        sub["institutional_support"] = support_entry

        # Score only the 4.2.8 rows here; the dashboard formatter scores 4.2.9 separately.
        financial_keys = [
            "funding_documentation", "institutional_affiliation",
            "corporate_sponsorship", "funding_portfolio", "nih_r50",
        ]
        scorable = [k for k in financial_keys if not sub[k].get("not_collected")]
        score = sum(1 for k in scorable if sub[k].get("passing"))
        max_score = len(scorable)
        if not max_score:
            return {
                "score": None, "max_score": 0, "percentage": None,
                "status": "not_collected", "sub_scores": sub,
            }
        return {
            "score": score,
            "max_score": max_score,
            "percentage": round(score / max_score * 100, 2),
            "sub_scores": sub,
        }

    def _empty_result(self, repo_name: str) -> Dict[str, Any]:
        return {
            "package_name": repo_name,
            "repository": "unknown",
            "timestamp": self.forge.get_timestamp(),
            "funding_files": {"found": [], "platforms": []},
            "grants": [],
            "affiliations": {"organizations": [], "sampled": 0, "with_affiliation": 0},
            "owner_type": None,
            "overall_score": {"score": 0, "max_score": 5, "percentage": 0, "sub_scores": {}},
        }
