"""MathJobs.org adapter — reads the public HTML listing via dukeboard.

(The public_job_boards JSON feed answers "ERROR: feature disabled." since
2026-12-01; see dukeboard.py.)
"""
import re

from . import dukeboard

BASE = "https://www.mathjobs.org"
LIST_URL = BASE + "/jobs?joblst-0-0------"  # the page's own "all..." link
DETAIL_PATH = "/jobs/list/"


# MathJobs "type" field → our normalized position type
TYPE_MAP = {
    "Tenured/Tenure-track faculty": "tenure_track",
    "Tenured & Senior faculty": "tenure_track",
    "Open Rank": "tenure_track",
    "Postdoctoral": "postdoc",
    "Fellowship or award": "postdoc",
    "Teaching stream faculty": "lecturer",
    "Non tenure-track faculty": None,  # decide from title
    "Non-regular rank faculty": None,
    "Administration": "other",
    "Student programs": "other",
    "BEGIN": "other",
    "Other": None,
}


_TEACHING = re.compile(
    r"lecturer|instructor|teaching (professor|faculty|assistant prof)|teaching term"
    r"|professor of (the )?practice|adjunct"
    r"|charg[ée]e? .{0,25}d.enseignement"
)
# contract / casual signals: never promote these to tenure-track
_NOT_TT = re.compile(
    r"part[- ]time|limited[- ]term|\bterm (appointment|position)|, term\b"
    r"|clinical|\bintern\b|\btutor\b"
)
# any professor rank, however written: "Assistant Professor", "Asst. Prof.",
# "Assistant Prof", bare "Professor", "Professorship", French "Professeur(e)"
_PROFESSOR = re.compile(r"\bprof\b|\bprofess(or|eur)")
# rank-silent tenure-stream openings: "Faculty Position", "Open Rank",
# "Faculty, Mathematics", Tier 2 (early-career) Canada Research Chairs
_FACULTY_OPENING = re.compile(
    r"faculty (positions?|vacanc|openings?)|\bfaculty\s*[,–-]\s*math|open[- ]rank"
    r"|tier 2 canada research chair|canada research chair,? tier 2"
)


def classify_type(mj_type, title):
    t = (title or "").lower()
    mapped = TYPE_MAP.get(mj_type or "", None)
    if mapped:
        return mapped
    # Fall back to title keywords
    if re.search(r"post[- ]?doc|research (fellow|associate)|fellowship", t):
        return "postdoc"
    if "visiting" in t:
        return "visiting"
    # "Non-Tenure-Track ..." contains "tenure-track": check the negation first
    if re.search(r"non[- ]?tenure", t):
        return "lecturer"
    if re.search(r"tenure[- ]track|tenured", t):
        return "tenure_track"
    if _TEACHING.search(t):
        return "lecturer"
    if re.search(r"assistant professor|associate professor|full professor|professor of", t):
        return "tenure_track"
    # wider rank / opening wording, unless the title says it is contract work
    if not _NOT_TT.search(t) and (_PROFESSOR.search(t) or _FACULTY_OPENING.search(t)):
        # untyped professor / faculty listings are usually tenure-stream
        return "tenure_track"
    return "other"


def _us_ca(ad, detail):
    return detail.get("country") in ("US", "CA")


def fetch(budget_s=None):
    return [
        dukeboard.to_job(
            "mathjobs", BASE, DETAIL_PATH, a, d,
            classify_type(d.get("type"), a["title"] + " " + a["tag"]),
        )
        for a, d in dukeboard.fetch_board("mathjobs", BASE, LIST_URL, DETAIL_PATH, _us_ca, budget_s)
    ]


if __name__ == "__main__":
    js = fetch()
    print(f"{len(js)} US/CA jobs from MathJobs")
