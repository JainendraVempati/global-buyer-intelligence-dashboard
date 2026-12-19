
import asyncio
from pathlib import Path
from urllib.parse import quote_plus

from playwright.async_api import async_playwright

from modules.query_engine import analyze_query


BASE_DIR = Path(__file__).resolve().parent.parent

CHROME_PATH = r"C:\Program Files\Google\Chrome\Application\chrome.exe"

PROFILE_DIR = BASE_DIR / "data" / "linkedin_automation_profile"


def clean_queries(search_queries):
    """Remove empty and duplicate queries while preserving order."""

    if not isinstance(search_queries, list):
        return []

    cleaned = []
    seen = set()

    for query in search_queries:

        if not isinstance(query, str):
            continue

        query = query.strip()

        if not query:
            continue

        normalized = query.casefold()

        if normalized not in seen:
            cleaned.append(query)
            seen.add(normalized)

    return cleaned


async def search_linkedin(search_queries):

    queries = clean_queries(search_queries)

    if not queries:
        print("\nNo valid search queries received.")
        print("LinkedIn search cannot continue.")
        return []

    if not Path(CHROME_PATH).exists():
        print("\nChrome executable was not found:")
        print(CHROME_PATH)
        return []

    PROFILE_DIR.mkdir(parents=True, exist_ok=True)

    search_results = []

    async with async_playwright() as p:

        context = await p.chromium.launch_persistent_context(
            user_data_dir=str(PROFILE_DIR),
            executable_path=CHROME_PATH,
            headless=False,
            viewport=None
        )

        try:

            page = (
                context.pages[0]
                if context.pages
                else await context.new_page()
            )

            for index, query in enumerate(queries, start=1):

                search_url = (
                    "https://www.linkedin.com/search/results/content/"
                    f"?keywords={quote_plus(query)}"
                )

                print("\n" + "=" * 55)
                print(f"SEARCH {index}/{len(queries)}")
                print("=" * 55)

                print("Query:", query)

                try:

                    await page.goto(
                        search_url,
                        wait_until="domcontentloaded",
                        timeout=120000
                    )

                    await page.wait_for_timeout(5000)

                    current_url = page.url
                    page_title = await page.title()

                    print("Search URL:", current_url)
                    print("Page title:", page_title)

                    # Check whether the expected search page opened.
                    if "linkedin.com" not in current_url:
                        status = "UNEXPECTED_PAGE"

                    elif "/login" in current_url or "/authwall" in current_url:
                        status = "LOGIN_REQUIRED"

                    else:
                        status = "OPENED"

                    search_results.append({
                        "query": query,
                        "search_url": search_url,
                        "current_url": current_url,
                        "page_title": page_title,
                        "status": status
                    })

                    print("Status:", status)

                except Exception as error:

                    print("Search failed:", error)

                    search_results.append({
                        "query": query,
                        "search_url": search_url,
                        "current_url": None,
                        "page_title": None,
                        "status": "FAILED",
                        "error": str(error)
                    })

                if index < len(queries):

                    input(
                        "\nReview this search page. "
                        "Press ENTER for the next search..."
                    )

        finally:

            await context.close()

    print("\n========== LINKEDIN SEARCH SUMMARY ==========")

    print("Total queries:", len(queries))

    successful = sum(
        1 for item in search_results
        if item["status"] == "OPENED"
    )

    print("Pages opened:", successful)
    print("Other results:", len(search_results) - successful)

    return search_results


async def main():

    print("\n========== UNIVERSAL SEARCH ENGINE ==========")

    user_query = input(
        "\nEnter your recruitment or B2B search request: "
    ).strip()

    if not user_query:
        print("Search request cannot be empty.")
        return

    print("\nGenerating search queries...")

    analysis = analyze_query(user_query)

    if not analysis:
        print("Query analysis failed.")
        return

    search_queries = analysis.get("search_queries", [])

    if not search_queries:
        print("\nNo search queries were generated.")
        print("Please review the query engine output.")
        return

    print("\nSearch mode:", analysis.get("search_mode"))
    print("Search intent:", analysis.get("search_intent"))

    print("\nGenerated queries:")

    for index, query in enumerate(search_queries, start=1):
        print(f"{index}. {query}")

    confirmation = input(
        "\nProceed with LinkedIn searches? (yes/no): "
    ).strip().lower()

    if confirmation != "yes":
        print("Search cancelled.")
        return

    results = await search_linkedin(search_queries)

    print("\nSearch session completed.")
    print("Search records returned:", len(results))


if __name__ == "__main__":
    asyncio.run(main())
