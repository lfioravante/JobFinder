#!/usr/bin/env python3
import asyncio
import html
import json
import os
import random
import re
import subprocess
import sys
from pathlib import Path

import requests
import yaml

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT / "scripts"))
from db_ops import get_existing_external_ids, open_db, set_circuit_state, upsert_job

DB_PATH = str(REPO_ROOT / "data" / "jobs_pipeline.db")
PROFILE_PATH = REPO_ROOT / "skill" / "references" / "candidate-profile.yaml"
CDP_URL = os.environ.get("BROWSER_CDP_URL", "http://127.0.0.1:9222")
MAX_IDS_PER_URL = 30
MAX_DETAILS_PER_PLATFORM = 35


def load_profile() -> dict:
    with open(PROFILE_PATH, "r", encoding="utf-8") as f:
        return yaml.safe_load(f)


def title_should_skip(title: str, filters: dict) -> bool:
    t = (title or "").lower()
    if not t:
        return False
    return any(skip.lower() in t for skip in filters.get("skip_keywords", []))


def passes_deterministic_filter(job: dict, filters: dict) -> bool:
    blob = f"{job.get('title', '')} {job.get('company', '')} {job.get('description', '')}".lower()
    company_l = (job.get("company") or "").lower()

    for blocked in filters.get("blocked_companies", []):
        if blocked.lower() in company_l:
            return False

    for skip in filters.get("skip_keywords", []):
        if skip.lower() in blob:
            return False

    req = filters.get("required_any_keywords", [])
    if req and not any(k.lower() in blob for k in req):
        return False

    return True


def strip_html(raw: str) -> str:
    text = html.unescape(html.unescape(raw or ""))
    return re.sub(r"<[^>]+>", " ", text).strip()


def alert_telegram(message: str) -> None:
    subprocess.run(["hermes", "send", "--to", "telegram", message], check=False)


def circuit_is_closed(platform: str) -> bool:
    conn = open_db(DB_PATH)
    try:
        row = conn.execute(
            "SELECT circuit_state FROM platform_control WHERE platform = ?", (platform,)
        ).fetchone()
        return bool(row and row["circuit_state"] == "CLOSED")
    finally:
        conn.close()


def collect_greenhouse(slugs: list[str], filters: dict) -> int:
    added = 0
    for slug in slugs:
        try:
            resp = requests.get(
                f"https://boards-api.greenhouse.io/v1/boards/{slug}/jobs?content=true", timeout=20
            )
            if resp.status_code != 200:
                continue
            for item in resp.json().get("jobs", []):
                job = {
                    "source": "greenhouse",
                    "external_job_id": item["id"],
                    "company": slug,
                    "title": item.get("title", ""),
                    "location": (item.get("location") or {}).get("name", ""),
                    "url": item.get("absolute_url", ""),
                    "description": strip_html(item.get("content", ""))[:4000],
                }
                if passes_deterministic_filter(job, filters) and upsert_job(DB_PATH, job):
                    added += 1
        except requests.RequestException:
            continue
    return added


def collect_lever(slugs: list[str], filters: dict) -> int:
    added = 0
    for slug in slugs:
        try:
            resp = requests.get(f"https://api.lever.co/v0/postings/{slug}?mode=json", timeout=20)
            if resp.status_code != 200:
                resp = requests.get(
                    f"https://api.eu.lever.co/v0/postings/{slug}?mode=json", timeout=20
                )
            if resp.status_code != 200:
                continue
            for item in resp.json():
                cats = item.get("categories") or {}
                job = {
                    "source": "lever",
                    "external_job_id": item["id"],
                    "company": slug,
                    "title": item.get("text", ""),
                    "location": cats.get("location", ""),
                    "url": item.get("hostedUrl", ""),
                    "description": (item.get("descriptionPlain") or "")[:4000],
                }
                if passes_deterministic_filter(job, filters) and upsert_job(DB_PATH, job):
                    added += 1
        except requests.RequestException:
            continue
    return added


def collect_ashby(slugs: list[str], filters: dict) -> int:
    added = 0
    for slug in slugs:
        try:
            resp = requests.get(
                f"https://api.ashbyhq.com/posting-api/job-board/{slug}?includeCompensation=true",
                timeout=20,
            )
            if resp.status_code != 200:
                continue
            postings = resp.json().get("jobs", [])
            if not postings:
                continue
            for item in postings:
                if not item.get("isListed", True):
                    continue
                job = {
                    "source": "ashby",
                    "external_job_id": item["id"],
                    "company": slug,
                    "title": item.get("title", ""),
                    "location": item.get("location", ""),
                    "url": item.get("jobUrl", ""),
                    "description": strip_html(item.get("descriptionHtml", ""))[:4000],
                }
                if passes_deterministic_filter(job, filters) and upsert_job(DB_PATH, job):
                    added += 1
        except requests.RequestException:
            continue
    return added


async def detect_antibot_or_auth(page) -> str | None:
    url = page.url.lower()
    if "/login" in url or "/checkpoint/challenge" in url or "/account/login" in url:
        return "OPEN_AUTH"
    try:
        has_captcha = await page.evaluate(
            """() => Boolean(
                document.querySelector('iframe[src*="challenges.cloudflare.com"]') ||
                document.querySelector('[name="cf-turnstile-response"]') ||
                document.querySelector('script[src*="arkoselabs.com"]')
            )"""
        )
        if has_captcha:
            return "OPEN_CAPTCHA"
    except Exception:
        pass
    return None


async def collect_linkedin_cdp(context, urls: list[str], filters: dict) -> int:
    if not urls or not circuit_is_closed("linkedin"):
        return 0

    existing_ids = get_existing_external_ids(DB_PATH, "linkedin")
    pending_ids: list[str] = []
    seen_ids: set[str] = set(existing_ids)
    added = 0

    page = await context.new_page()
    try:
        for search_url in urls:
            await page.goto(search_url, wait_until="domcontentloaded", timeout=25000)
            try:
                await page.wait_for_selector(
                    '[data-occludable-job-id], [data-job-id], a[href*="/jobs/view/"]',
                    timeout=6000,
                )
            except Exception:
                pass

            blocker = await detect_antibot_or_auth(page)
            if blocker:
                set_circuit_state(DB_PATH, "linkedin", blocker, f"Detectado em {page.url}")
                alert_telegram(
                    f"BLOQUEIO [LINKEDIN]: {blocker} detectado na busca. "
                    f"Coleta pausada. Resolva no Chrome persistente e redefina circuit_state para CLOSED."
                )
                return added

            await page.evaluate(
                """() => {
                    const list = document.querySelector('.jobs-search-results-list, .scaffold-layout__list');
                    if (list) list.scrollTop = list.scrollHeight;
                    window.scrollBy(0, 1200);
                }"""
            )
            await asyncio.sleep(random.uniform(0.9, 1.5))

            candidates = await page.evaluate(
                """() => {
                    const found = new Map();
                    for (const el of document.querySelectorAll('[data-occludable-job-id], [data-job-id]')) {
                        const id = el.getAttribute('data-occludable-job-id') || el.getAttribute('data-job-id');
                        if (id && /^\\d+$/.test(id) && !found.has(id)) {
                            const t = el.querySelector('a, strong, h3, .job-card-list__title');
                            found.set(id, t ? t.innerText.trim() : '');
                        }
                    }
                    for (const a of document.querySelectorAll('a[href*="/jobs/view/"]')) {
                        const m = (a.getAttribute('href') || '').match(/\\/jobs\\/view\\/(\\d+)/);
                        if (m && !found.has(m[1])) {
                            found.set(m[1], (a.innerText || '').trim());
                        }
                    }
                    const curr = window.location.href.match(/currentJobId=(\\d+)/);
                    if (curr && !found.has(curr[1])) {
                        found.set(curr[1], '');
                    }
                    return Array.from(found.entries());
                }"""
            )

            new_here = 0
            for job_id, preview_title in candidates[:MAX_IDS_PER_URL]:
                if job_id in seen_ids or title_should_skip(preview_title, filters):
                    continue
                seen_ids.add(job_id)
                pending_ids.append(job_id)
                new_here += 1

            print(
                f"[LinkedIn] {len(candidates)} encontrados, {new_here} novos elegíveis",
                file=sys.stderr,
            )

        for job_id in pending_ids[:MAX_DETAILS_PER_PLATFORM]:
            try:
                job_url = f"https://www.linkedin.com/jobs/view/{job_id}/"
                await page.goto(job_url, wait_until="domcontentloaded", timeout=20000)
                try:
                    await page.wait_for_selector(
                        "#job-details, .jobs-description__content, article", timeout=5000
                    )
                except Exception:
                    pass

                blocker = await detect_antibot_or_auth(page)
                if blocker:
                    set_circuit_state(DB_PATH, "linkedin", blocker, f"Detectado em {page.url}")
                    alert_telegram(f"BLOQUEIO [LINKEDIN]: {blocker} na vaga {job_id}.")
                    return added

                data = await page.evaluate(
                    """() => {
                        const pick = (sels) => {
                            for (const s of sels) {
                                const el = document.querySelector(s);
                                if (el && el.innerText && el.innerText.trim()) return el.innerText.trim();
                            }
                            return '';
                        };
                        return {
                            title: pick(['h1', '.job-details-jobs-unified-top-card__job-title', '.t-24.t-bold']),
                            company: pick(['.job-details-jobs-unified-top-card__company-name', 'a[href*="/company/"]']),
                            location: pick(['.job-details-jobs-unified-top-card__primary-description-container', '.job-details-jobs-unified-top-card__bullet']),
                            desc: pick(['#job-details', '.jobs-description__content', 'article'])
                        };
                    }"""
                )

                title = data.get("title", "")
                desc = data.get("desc", "")[:4000]
                if not title or not desc:
                    continue

                job = {
                    "source": "linkedin",
                    "external_job_id": job_id,
                    "company": data.get("company") or "Não informada",
                    "title": title,
                    "location": (data.get("location") or "")[:120],
                    "url": job_url,
                    "description": desc,
                }
                if passes_deterministic_filter(job, filters) and upsert_job(DB_PATH, job):
                    added += 1

                await asyncio.sleep(random.uniform(0.8, 1.6))
            except Exception:
                continue
    finally:
        await page.close()
    return added


async def collect_indeed_cdp(context, urls: list[str], filters: dict) -> int:
    if not urls or not circuit_is_closed("indeed"):
        return 0

    existing_ids = get_existing_external_ids(DB_PATH, "indeed")
    pending_keys: list[str] = []
    seen_keys: set[str] = set(existing_ids)
    added = 0

    page = await context.new_page()
    try:
        for search_url in urls:
            await page.goto(search_url, wait_until="domcontentloaded", timeout=25000)
            try:
                await page.wait_for_selector("a[data-jk]", timeout=6000)
            except Exception:
                pass

            blocker = await detect_antibot_or_auth(page)
            if blocker:
                set_circuit_state(DB_PATH, "indeed", blocker, f"Detectado em {page.url}")
                alert_telegram(
                    f"BLOQUEIO [INDEED]: {blocker} detectado na busca. "
                    f"Coleta pausada. Resolva no Chrome persistente e redefina circuit_state para CLOSED."
                )
                return added

            candidates = await page.evaluate(
                """() => {
                    const found = new Map();
                    for (const a of document.querySelectorAll('a[data-jk]')) {
                        const jk = a.getAttribute('data-jk');
                        if (jk && !found.has(jk)) {
                            found.set(jk, (a.innerText || '').trim());
                        }
                    }
                    return Array.from(found.entries());
                }"""
            )

            new_here = 0
            for job_key, preview_title in candidates[:MAX_IDS_PER_URL]:
                if job_key in seen_keys or title_should_skip(preview_title, filters):
                    continue
                seen_keys.add(job_key)
                pending_keys.append(job_key)
                new_here += 1

            print(
                f"[Indeed] {len(candidates)} encontrados, {new_here} novos elegíveis",
                file=sys.stderr,
            )
            await asyncio.sleep(random.uniform(0.7, 1.3))

        for job_key in pending_keys[:MAX_DETAILS_PER_PLATFORM]:
            try:
                job_url = f"https://br.indeed.com/viewjob?jk={job_key}"
                await page.goto(job_url, wait_until="domcontentloaded", timeout=20000)
                try:
                    await page.wait_for_selector("#jobDescriptionText", timeout=5000)
                except Exception:
                    pass

                blocker = await detect_antibot_or_auth(page)
                if blocker:
                    set_circuit_state(DB_PATH, "indeed", blocker, f"Detectado em {page.url}")
                    alert_telegram(f"BLOQUEIO [INDEED]: {blocker} na vaga {job_key}.")
                    return added

                data = await page.evaluate(
                    """() => {
                        const pick = (sels) => {
                            for (const s of sels) {
                                const el = document.querySelector(s);
                                if (el && el.innerText && el.innerText.trim()) return el.innerText.trim();
                            }
                            return '';
                        };
                        return {
                            title: pick(['h1.jobsearch-JobInfoHeader-title', '[data-testid="jobsearch-JobInfoHeader-title"]', 'h2.jobsearch-JobInfoHeader-title']),
                            company: pick(['[data-testid="inlineHeader-companyName"]', '[data-company-name="true"]']),
                            location: pick(['[data-testid="inlineHeader-companyLocation"]', '[data-testid="job-location"]']),
                            desc: pick(['#jobDescriptionText'])
                        };
                    }"""
                )

                title = data.get("title", "")
                desc = data.get("desc", "")[:4000]
                if not title or not desc or title.lower().startswith(("vagas:", "0 vagas")):
                    continue

                job = {
                    "source": "indeed",
                    "external_job_id": job_key,
                    "company": data.get("company") or "Não informada",
                    "title": title,
                    "location": (data.get("location") or "")[:120],
                    "url": job_url,
                    "description": desc,
                }
                if passes_deterministic_filter(job, filters) and upsert_job(DB_PATH, job):
                    added += 1

                await asyncio.sleep(random.uniform(0.8, 1.6))
            except Exception:
                continue
    finally:
        await page.close()
    return added


async def run_cdp_collectors(li_urls: list[str], in_urls: list[str], filters: dict) -> int:
    from patchright.async_api import async_playwright

    async with async_playwright() as p:
        browser = await p.chromium.connect_over_cdp(CDP_URL)
        context = browser.contexts[0]
        li_added, in_added = await asyncio.gather(
            collect_linkedin_cdp(context, li_urls, filters),
            collect_indeed_cdp(context, in_urls, filters),
        )
        return li_added + in_added


def main():
    profile = load_profile()
    filters = profile.get("deterministic_filters", {})
    sources = profile.get("sources", {})

    total = 0
    total += collect_greenhouse(sources.get("greenhouse_slugs", []), filters)
    total += collect_lever(sources.get("lever_slugs", []), filters)
    total += collect_ashby(sources.get("ashby_slugs", []), filters)

    li_urls = sources.get("linkedin_search_urls", [])
    in_urls = sources.get("indeed_search_urls", [])
    if li_urls or in_urls:
        try:
            requests.get(f"{CDP_URL}/json/version", timeout=3).raise_for_status()
            total += asyncio.run(run_cdp_collectors(li_urls, in_urls, filters))
        except Exception as exc:
            print(f"Erro ao conectar ao Chrome CDP em {CDP_URL}: {exc}", file=sys.stderr)
            sys.exit(1)

    print(f"[Resumo] Novas vagas inseridas no SQLite: {total}", file=sys.stderr)
    print(json.dumps({"wakeAgent": False}))


if __name__ == "__main__":
    main()
