
import asyncio
from pathlib import Path
from playwright.async_api import async_playwright

BASE_DIR = Path(__file__).resolve().parent.parent

CHROME_PATH = r"C:\Program Files\Google\Chrome\Application\chrome.exe"

# Dedicated persistent automation profile
PROFILE_DIR = BASE_DIR / "data" / "linkedin_automation_profile"

LINKEDIN_URL = "https://www.linkedin.com/feed/"


async def main():

    PROFILE_DIR.mkdir(parents=True, exist_ok=True)

    async with async_playwright() as p:

        print("Starting LinkedIn automation browser...")

        context = await p.chromium.launch_persistent_context(
            user_data_dir=str(PROFILE_DIR),
            executable_path=CHROME_PATH,
            headless=False,
            viewport=None,
            args=[
                "--start-maximized",
                "--no-first-run",
                "--no-default-browser-check"
            ]
        )

        try:
            page = context.pages[0] if context.pages else await context.new_page()

            print("Opening LinkedIn...")

            await page.goto(
                LINKEDIN_URL,
                wait_until="domcontentloaded",
                timeout=120000
            )

            print("Current URL:", page.url)
            print("Page title:", await page.title())

            if "login" in page.url.lower():
                print("\nPlease log in manually to LinkedIn.")
                await page.wait_for_url(
                    lambda url: "linkedin.com" in str(url)
                    and "login" not in str(url).lower(),
                    timeout=0
                )

            print("\nLinkedIn session is ready.")
            print("Your login will be retained in this browser profile.")

            input("\nPress ENTER to close the browser...")

        finally:
            await context.close()


if __name__ == "__main__":
    asyncio.run(main())
