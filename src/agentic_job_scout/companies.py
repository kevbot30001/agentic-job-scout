"""Check the company directory, or find a company's public job board.

uv run job-scout-companies check            # read every directory board once
uv run job-scout-companies find "Hugging Face"
"""

from __future__ import annotations

import argparse
import asyncio

from .sources import ats, search
from .sources.directory import load_directory, resolve_company
from .sources.http import PoliteClient, SourceError


async def check() -> int:
    bad = 0
    async with PoliteClient() as client:
        for company in load_directory():
            try:
                if company.ats == "greenhouse":
                    fetch = await ats.fetch_greenhouse(client, company.slug)
                elif company.ats == "lever":
                    fetch = await ats.fetch_lever(client, company.slug)
                elif company.ats == "ashby":
                    fetch = await ats.fetch_ashby(client, company.slug)
                elif company.ats == "workday":
                    fetch = await search.search_workday(
                        client,
                        company=company.name,
                        tenant=company.slug,
                        host=company.host or "",
                        site=company.site or "",
                        query="engineer",
                        max_results=20,
                    )
                    await asyncio.sleep(1.5)
                else:
                    fetch = await search.search_amazon(
                        client, "engineer", countries=["SGP"], max_results=20
                    )
                print(f"ok    {company.name:<16} {company.board:<28} {len(fetch.postings):>5}")
            except SourceError as exc:
                bad += 1
                print(f"FAIL  {company.name:<16} {company.board:<28} {exc}")
    return 1 if bad else 0


async def find(name: str) -> int:
    async with PoliteClient() as client:
        company = await resolve_company(client, name)
    if company is None:
        print(f"No Greenhouse, Ashby or Lever board found for {name!r}.")
        return 1
    print(f'{{"name": "{company.name}", "ats": "{company.ats}", "slug": "{company.slug}"}}')
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Job Scout company directory tools")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("check")
    finder = sub.add_parser("find")
    finder.add_argument("name")
    args = parser.parse_args(argv)
    return asyncio.run(check() if args.command == "check" else find(args.name))


if __name__ == "__main__":
    raise SystemExit(main())
