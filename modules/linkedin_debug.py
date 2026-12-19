
import asyncio
from pathlib import Path
from playwright.async_api import async_playwright

BASE_DIR = Path(__file__).resolve().parent.parent

CHROME_PATH = r"C:\Program Files\Google\Chrome\Application\chrome.exe"
PROFILE_DIR = BASE_DIR / "data" / "linkedin_automation_profile"


async def main():

    async with async_playwright() as p:

        context = await p.chromium.launch_persistent_context(
            user_data_dir=str(PROFILE_DIR),
            executable_path=CHROME_PATH,
            headless=False,
            viewport=None
        )

        try:
            page = context.pages[0] if context.pages else await context.new_page()

            await page.goto(
                "https://www.linkedin.com/search/results/content/?keywords=Python%20Developer%20C2C%20requirements%20USA",
                wait_until="domcontentloaded",
                timeout=120000
            )

            await page.wait_for_timeout(7000)

            print("\nPAGE TITLE:", await page.title())
            print("CURRENT URL:", page.url)

            # Inspect possible post containers
            selectors = [
                "div.feed-shared-update-v2",
                "div[data-urn]",
                "div[data-view-name]",
                "article",
                "div.occludable-update",
                "li"
            ]

            print("\n--- SELECTOR INSPECTION ---")

            for selector in selectors:
                count = await page.locator(selector).count()
                print(f"{selector}: {count}")

            # Save actual page HTML for inspection
            html = await page.content()

            output = BASE_DIR / "data" / "linkedin_page.html"
            output.write_text(html, encoding="utf-8")

            print("\nPage HTML saved to:", output)

            input("\nPress ENTER to close...")

        finally:
            await context.close()


if __name__ == "__main__":
    asyncio.run(main())
