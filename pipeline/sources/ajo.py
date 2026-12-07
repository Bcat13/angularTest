"""AcademicJobsOnline adapter — same Duke-built board as MathJobs, read via dukeboard.

AJO hosts all disciplines and its list page doesn't show subjects, so each
ad's detail page is read once (cached) and we keep US/CA ads whose subject or
title look mathematical.
"""
from . import dukeboard
from .common import looks_mathy
from .mathjobs import classify_type

BASE = "https://academicjobsonline.org"
LIST_URL = BASE + "/ajo?joblst-0-0-0-0------"  # the page's own "all..." link
DETAIL_PATH = "/ajo/jobs/"


def _us_ca_math(ad, detail):
    return detail.get("country") in ("US", "CA") and (
        looks_mathy(detail.get("subject", "")) or looks_mathy(ad["title"])
    )


def fetch(budget_s=None):
    return [
        dukeboard.to_job("ajo", BASE, DETAIL_PATH, a, d, classify_type(d.get("type"), a["title"]))
        for a, d in dukeboard.fetch_board("ajo", BASE, LIST_URL, DETAIL_PATH, _us_ca_math, budget_s)
    ]


if __name__ == "__main__":
    print(f"{len(fetch())} US/CA math jobs from AJO")
