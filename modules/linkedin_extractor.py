import asyncio
import json
import re
from datetime import datetime
from pathlib import Path
from urllib.parse import quote_plus, urlparse, parse_qs, unquote

from playwright.async_api import async_playwright, TimeoutError as PlaywrightTimeoutError

from modules.query_engine import analyze_query


# ============================================================
# CONFIGURATION
# ============================================================

CHROME_PATH = r"C:\Program Files\Google\Chrome\Application\chrome.exe"

BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = BASE_DIR / "data"

PROFILE_DIR = DATA_DIR / "linkedin_automation_profile"
OUTPUT_FILE = DATA_DIR / "linkedin_posts.json"
PROGRESS_FILE = DATA_DIR / "linkedin_extraction_progress.json"
DEBUG_DIR = DATA_DIR / "linkedin_debug"

SCROLL_ROUNDS = 6
SCROLL_WAIT_MS = 2500
MAX_RETRIES = 2
PAGE_LOAD_TIMEOUT = 120000

DEBUG_DIR.mkdir(parents=True, exist_ok=True)
DATA_DIR.mkdir(parents=True, exist_ok=True)


# ============================================================
# TEXT HELPERS
# ============================================================

def clean_text(value):
    if not value:
        return ""

    value = str(value).replace("\u200b", "").replace("\xa0", " ")
    value = re.sub(r"\s+", " ", value)
    return value.strip()


def normalize_content(content):
    content = clean_text(content).lower()
    content = re.sub(r"https?://\S+", "", content)
    content = re.sub(r"[^\w\s]", " ", content)
    content = re.sub(r"\s+", " ", content)
    return content.strip()


def clean_queries(queries):
    result = []
    seen = set()

    if not isinstance(queries, list):
        return result

    for query in queries:
        if not isinstance(query, str):
            continue

        query = clean_text(query)
        if query and query.lower() not in seen:
            seen.add(query.lower())
            result.append(query)

    return result


# ============================================================
# LINKEDIN URL HELPERS
# ============================================================

def extract_activity_urn(value):
    """Find an activity URN in a URL, attribute, or arbitrary text."""
    if not value:
        return None

    decoded = unquote(str(value))

    match = re.search(r"urn:li:activity:\d+", decoded, re.IGNORECASE)
    if match:
        return match.group(0)

    try:
        parsed = urlparse(decoded)
        params = parse_qs(parsed.query)

        for values in params.values():
            for item in values:
                match = re.search(
                    r"urn:li:activity:\d+",
                    unquote(item),
                    re.IGNORECASE
                )
                if match:
                    return match.group(0)
    except Exception:
        pass

    return None


def make_post_url(urn):
    if not urn:
        return None
    return f"https://www.linkedin.com/feed/update/{urn}/"


def normalize_linkedin_url(url):
    if not url:
        return None

    url = unquote(str(url).strip())

    if url.startswith("/"):
        url = "https://www.linkedin.com" + url

    if "linkedin.com" not in url.lower():
        return None

    # Remove tracking/query parameters while retaining the useful path.
    parsed = urlparse(url)
    path = parsed.path.rstrip("/")

    if not path:
        return None

    return f"https://www.linkedin.com{path}/"


# ============================================================
# DATE EXTRACTION
# ============================================================

def extract_relative_date(card_text):
    patterns = [
        r"\b\d+\s*(?:s|sec|secs|m|min|mins|h|hr|hrs|d|w|wk|mo|yr)\b",
        r"\b(?:just now|yesterday|today)\b",
    ]

    for pattern in patterns:
        match = re.search(pattern, card_text or "", re.IGNORECASE)
        if match:
            return match.group(0)

    return None


# ============================================================
# POST EXTRACTION
# ============================================================

async def extract_card_data(card):
    """
    Extracts fields from both newer LinkedIn role=listitem cards
    and older feed-full-update cards.

    LinkedIn changes its DOM frequently. Missing fields are kept
    as None/empty values rather than guessed.
    """

    data = await card.evaluate(r"""(card) => {
        const clean = (value) =>
            (value || '')
                .replace(/\u200b/g, '')
                .replace(/\xa0/g, ' ')
                .replace(/\s+/g, ' ')
                .trim();

        const textOf = (element) =>
            element ? clean(element.innerText || element.textContent) : '';

        // ----------------------------------------------------
        // POST CONTENT
        // ----------------------------------------------------

        const contentSelectors = [
            '[data-testid="expandable-text-box"]',
            '[data-view-name="feed-commentary"]',
            '.feed-shared-update-v2__description',
            '.update-components-text',
            '.feed-shared-text'
        ];

        let content = '';

        for (const selector of contentSelectors) {
            const element = card.querySelector(selector);
            if (element) {
                content = textOf(element);
                if (content) break;
            }
        }

        // Fallback: use the card text, but avoid returning it
        // when it appears to be only header/navigation content.
        if (!content) {
            const fallback = textOf(card);
            if (fallback.length > 40) content = fallback;
        }

        // ----------------------------------------------------
        // EMAIL ADDRESSES
        // ----------------------------------------------------

        const emails = [];

        card.querySelectorAll('a[href^="mailto:"]').forEach(a => {
            const email = (a.getAttribute('href') || '')
                .replace(/^mailto:/i, '')
                .split('?')[0]
                .trim();

            if (email) emails.push(email);
        });

        const emailRegex = /[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}/gi;
        emails.push(...(content.match(emailRegex) || []));

        // ----------------------------------------------------
        // PROFILE URL AND AUTHOR
        // ----------------------------------------------------

        let author = '';
        let profileUrl = '';

        const profileLinks = Array.from(
            card.querySelectorAll('a[href*="/in/"]')
        );

        for (const link of profileLinks) {
            const href = link.href || '';
            const label = clean(link.getAttribute('aria-label'));
            const linkText = textOf(link);

            // Avoid unrelated links whose text happens to contain
            // a profile URL.
            if (href.includes('/in/')) {
                profileUrl = href.split('?')[0].split('#')[0];
                author = label || linkText;
                if (author) break;
            }
        }

        // Try LinkedIn's actor/header regions if the profile link
        // is unavailable (common for group posts).
        if (!author) {
            const actorSelectors = [
                '[data-view-name="feed-actor"]',
                '[data-view-name="feed-actor-image"]',
                '.update-components-actor',
                '.feed-shared-actor'
            ];

            for (const selector of actorSelectors) {
                const actor = card.querySelector(selector);
                const actorText = textOf(actor);

                if (actorText && actorText.length < 180) {
                    author = actorText;
                    break;
                }
            }
        }

        // If the author text includes connection/profile suffixes,
        // remove those presentation labels.
        author = clean(author)
            .replace(/\s+Verified Profile.*$/i, '')
            .replace(/\s+Premium Profile.*$/i, '')
            .replace(/\s+\d+(?:st|nd|rd|th)\+.*$/i, '')
            .trim();

        // ----------------------------------------------------
        // GROUP NAME
        // ----------------------------------------------------

        let groupName = '';

        const groupLink = card.querySelector(
            'a[aria-label^="View group:"], a[href*="/groups/"]'
        );

        if (groupLink) {
            groupName = clean(
                groupLink.getAttribute('aria-label') ||
                textOf(groupLink)
            );
            groupName = groupName.replace(/^View group:\s*/i, '');
        }

        // ----------------------------------------------------
        // POST URL AND ACTIVITY URN
        // ----------------------------------------------------

        let activityUrn = '';
        let postUrl = '';

        const possibleValues = [];

        // Inspect links and common attributes on the card and
        // its descendants. LinkedIn may store the URN outside href.
        card.querySelectorAll('a[href]').forEach(a => {
            possibleValues.push(a.href || '');
            possibleValues.push(a.getAttribute('href') || '');
        });

        const attributeNames = [
            'data-urn',
            'data-id',
            'data-activity-urn',
            'data-update-urn',
            'data-entity-urn'
        ];

        [card, ...Array.from(card.querySelectorAll('*'))].forEach(el => {
            attributeNames.forEach(name => {
                const value = el.getAttribute && el.getAttribute(name);
                if (value) possibleValues.push(value);
            });
        });

        for (const value of possibleValues) {
            const decoded = (() => {
                try { return decodeURIComponent(value); }
                catch (e) { return value; }
            })();

            const match = decoded.match(/urn:li:activity:\d+/i);
            if (match) {
                activityUrn = match[0];
                break;
            }
        }

        // If no URN is found, look for a direct feed/update URL.
        if (!activityUrn) {
            for (const value of possibleValues) {
                const decoded = (() => {
                    try { return decodeURIComponent(value); }
                    catch (e) { return value; }
                })();

                const match = decoded.match(
                    /https?:\/\/(?:www\.)?linkedin\.com\/feed\/update\/[^"'?\s]+/i
                );

                if (match) {
                    postUrl = match[0].split('?')[0];
                    break;
                }

                const relMatch = decoded.match(/(\/feed\/update\/[^"'?\s]+)/i);
                if (relMatch) {
                    postUrl = 'https://www.linkedin.com' + relMatch[1].split('?')[0];
                    break;
                }
            }
        }

        // ----------------------------------------------------
        // DATE
        // ----------------------------------------------------

        let dateText = '';

        const timeElement = card.querySelector('time[datetime]');
        if (timeElement) {
            dateText = clean(
                timeElement.getAttribute('datetime') ||
                textOf(timeElement)
            );
        }

        if (!dateText) {
            const datePattern =
                /^(?:•\s*)?(?:\d+\s*(?:s|sec|secs|m|min|mins|h|hr|hrs|d|w|wk|mo|yr)|just now|yesterday|today)\b/i;

            const dateCandidates = Array.from(
                card.querySelectorAll('time, span[aria-hidden="true"], p, span')
            );

            for (const element of dateCandidates) {
                // Do not mistake text inside the post body for a date.
                if (
                    element.closest('[data-testid="expandable-text-box"]') ||
                    element.closest('[data-view-name="feed-commentary"]')
                ) {
                    continue;
                }

                const text = textOf(element);

                if (
                    text.length > 0 &&
                    text.length < 30 &&
                    datePattern.test(text)
                ) {
                    dateText = text;
                    break;
                }
            }
        }

        if (!dateText) {
            const cardText = textOf(card);
            const match = cardText.match(
                /\b(?:just now|yesterday|today|\d+\s*(?:s|sec|secs|m|min|mins|h|hr|hrs|d|w|wk|mo|yr))\b/i
            );
            if (match) dateText = match[0];
        }

        return {
            author,
            profile_url: profileUrl,
            group_name: groupName,
            date: dateText,
            content,
            activity_urn: activityUrn,
            post_url: postUrl,
            emails: [...new Set(emails)]
        };
    }
    """)

    data["author"] = clean_text(data.get("author"))
    data["profile_url"] = normalize_linkedin_url(data.get("profile_url"))
    data["group_name"] = clean_text(data.get("group_name"))
    data["date"] = clean_text(data.get("date"))
    data["content"] = clean_text(data.get("content"))

    data["activity_urn"] = extract_activity_urn(
        data.get("activity_urn") or data.get("post_url")
    )

    if data.get("activity_urn"):
        data["post_url"] = make_post_url(data["activity_urn"])
    else:
        data["post_url"] = normalize_linkedin_url(data.get("post_url"))

    data["emails"] = sorted({
        email.lower().strip()
        for email in data.get("emails", [])
        if email and re.fullmatch(
            r"[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}",
            email,
            re.IGNORECASE
        )
    })

    return data


async def expand_post_content(card):
    """Click the LinkedIn '... more' control when it is available."""
    selectors = [
        '[data-testid="expandable-text-button"]',
        'button[aria-label*="see more" i]',
        'button[aria-label*="show more" i]',
        'button:has-text("…more")',
        'button:has-text("...more")'
    ]

    for selector in selectors:
        try:
            button = card.locator(selector)
            if await button.count() > 0:
                await button.first.click(timeout=1500)
                await card.page.wait_for_timeout(250)
                return
        except Exception:
            continue


# ============================================================
# DUPLICATE DETECTION
# ============================================================

def make_deduplication_key(post):
    post_url = post.get("post_url")

    if post_url:
        return post_url.rstrip("/").lower()

    content = normalize_content(post.get("content", ""))

    if content:
        return content

    return None


# ============================================================
# SAVE FILES
# ============================================================

def save_json(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    temp_path = path.with_suffix(path.suffix + ".tmp")

    with open(temp_path, "w", encoding="utf-8") as file:
        json.dump(data, file, indent=4, ensure_ascii=False)

    temp_path.replace(path)


def save_progress(posts, completed_queries):
    save_json(
        PROGRESS_FILE,
        {
            "total_posts": len(posts),
            "completed_queries": completed_queries,
            "posts": posts
        }
    )


def save_final_posts(posts):
    save_json(OUTPUT_FILE, posts)


# ============================================================
# DEBUG SNAPSHOT
# ============================================================

async def save_debug_snapshot(page, query, attempt):
    safe_name = re.sub(r"[^A-Za-z0-9_-]+", "_", query)[:65]

    html_path = DEBUG_DIR / f"{safe_name}_attempt_{attempt}.html"
    screenshot_path = DEBUG_DIR / f"{safe_name}_attempt_{attempt}.png"

    try:
        html = await page.content()
        html_path.write_text(html, encoding="utf-8")

        await page.screenshot(
            path=str(screenshot_path),
            full_page=True
        )

        diagnostics = await page.evaluate("""
        () => ({
            title: document.title,
            url: location.href,
            bodyTextLength: document.body?.innerText?.length || 0,
            roleListItems: document.querySelectorAll('[role="listitem"]').length,
            expandableTextBoxes:
                document.querySelectorAll('[data-testid="expandable-text-box"]').length,
            oldFeedUpdates:
                document.querySelectorAll('div[data-view-name="feed-full-update"]').length,
            oldFeedCommentary:
                document.querySelectorAll('[data-view-name="feed-commentary"]').length,
            articleCount: document.querySelectorAll('article').length
        })
        """)

        print("\nDEBUG INFORMATION:")
        print(json.dumps(diagnostics, indent=4))
        print(f"HTML saved: {html_path}")
        print(f"Screenshot saved: {screenshot_path}")

    except Exception as error:
        print(f"Debug snapshot failed: {error}")


# ============================================================
# FIND POST CONTAINERS
# ============================================================

async def detect_post_containers(page, preferred_selector=None, verbose=True):
    """
    Prefer the newer LinkedIn listitem structure, then fall back
    to older layouts. The first selector matches the DOM structure
    observed in the user's successful extraction.
    """

    selectors = [
        '[role="listitem"]:has([data-testid="expandable-text-box"])',
        '[role="listitem"]',
        'div[data-view-name="feed-full-update"]',
        '[data-urn*="activity"]',
        'article',
        '.feed-shared-update-v2',
        '.occludable-update'
    ]
    if preferred_selector and preferred_selector in selectors:
        selectors = [preferred_selector] + [s for s in selectors if s != preferred_selector]

    for selector in selectors:
        try:
            locator = page.locator(selector)
            count = await locator.count()

            if count > 0:
                if verbose:
                    print(f"Detected selector: {selector}")
                    print(f"Detected containers: {count}")
                return locator

        except Exception:
            continue

    return None


# ============================================================
# WAIT FOR POSTS
# ============================================================

async def wait_for_posts(page):
    for _ in range(10):
        locator = await detect_post_containers(page)

        if locator:
            return locator

        await page.wait_for_timeout(1500)

    return None


# ============================================================
# SCROLL AND LOAD POSTS
# ============================================================

async def scroll_for_posts(page):
    prev_count = 0
    stagnant_rounds = 0
    for round_number in range(1, SCROLL_ROUNDS + 1):
        await page.evaluate("""
        () => {
            window.scrollTo({
                top: document.body.scrollHeight,
                behavior: 'instant'
            });
        }
        """)

        # Click "Show more results" if LinkedIn pauses infinite scroll behind a button
        try:
            show_more = page.locator("button:has-text('Show more results'), button:has-text('See more results')").first
            if await show_more.count() > 0 and await show_more.is_visible():
                await show_more.click()
                await page.wait_for_timeout(1500)
        except Exception:
            pass

        await page.wait_for_timeout(SCROLL_WAIT_MS)

        locator = await detect_post_containers(page)
        count = await locator.count() if locator else 0

        print(f"Scroll {round_number}: {count} detected containers")
        if count <= prev_count:
            stagnant_rounds += 1
            if round_number >= 4 and stagnant_rounds >= 2:
                break
        else:
            stagnant_rounds = 0
        prev_count = count


# ============================================================
# EXTRACT POSTS FROM ONE SEARCH
# ============================================================

async def ensure_authenticated(page, target_url):
    """If LinkedIn redirected to login/authwall, wait for manual sign-in and reload target_url."""
    cur = (page.url or "").lower()
    if any(token in cur for token in ("/login", "/authwall", "/checkpoint", "/uas/login")):
        print("\nLinkedIn requires sign-in. Please log in manually in the browser window...")
        await page.wait_for_url(
            lambda url: "linkedin.com" in str(url).lower()
            and not any(t in str(url).lower() for t in ("/login", "/authwall", "/checkpoint", "/uas/login")),
            timeout=300000,
        )
        await page.goto(
            target_url,
            wait_until="domcontentloaded",
            timeout=PAGE_LOAD_TIMEOUT,
        )
        await page.wait_for_timeout(4000)


async def extract_from_search(page, query):
    print(f"\nSearching: {query}")

    search_url = (
        "https://www.linkedin.com/search/results/content/"
        f"?keywords={quote_plus(query)}"
    )

    for attempt in range(1, MAX_RETRIES + 1):
        print(f"Attempt {attempt}/{MAX_RETRIES}")

        try:
            await page.goto(
                search_url,
                wait_until="domcontentloaded",
                timeout=PAGE_LOAD_TIMEOUT
            )

            await page.wait_for_timeout(5000)
            await ensure_authenticated(page, search_url)

            print("Waiting for post containers...")
            locator = await wait_for_posts(page)

            initial_count = await locator.count() if locator else 0
            print(f"Initial detected containers: {initial_count}")

            await scroll_for_posts(page)

            locator = await detect_post_containers(page)
            final_count = await locator.count() if locator else 0
            print(f"Final post containers: {final_count}")

            if final_count == 0:
                await save_debug_snapshot(page, query, attempt)
                continue

            extracted_posts = []

            for index in range(final_count):
                try:
                    # Re-fetch the locator because expanding a card
                    # may alter the page DOM.
                    current_locator = await detect_post_containers(page, verbose=False)

                    if not current_locator:
                        break
                    live_count = await current_locator.count()
                    if index >= live_count:
                        break

                    card = current_locator.nth(index)

                    await expand_post_content(card)
                    post = await extract_card_data(card)

                    if not post.get("content"):
                        continue

                    post["search_query"] = query
                    post["source"] = "LinkedIn"
                    post["extracted_at"] = datetime.now().isoformat(
                        timespec="seconds"
                    )

                    extracted_posts.append(post)

                except Exception as error:
                    print(f"Could not extract card {index + 1}: {error}")

            print(
                "Posts extracted from this search: "
                f"{len(extracted_posts)}"
            )

            if extracted_posts:
                return extracted_posts

            await save_debug_snapshot(page, query, attempt)

        except PlaywrightTimeoutError:
            print("Page loading timed out.")

        except Exception as error:
            print(f"Search extraction error: {error}")

    print(f"Search failed after all retries: {query}")
    return []


# ============================================================
# MULTI-QUERY EXTRACTION
# ============================================================

async def extract_posts(search_queries):
    search_queries = clean_queries(search_queries)

    if not search_queries:
        print("No valid search queries received.")
        return []

    all_posts = []
    seen_keys = set()
    completed_queries = []
    duplicates_skipped = 0

    async with async_playwright() as playwright:
        launch_kwargs = {
            "user_data_dir": str(PROFILE_DIR),
            "headless": False,
            "viewport": {
                "width": 1440,
                "height": 1000
            },
            "args": [
                "--disable-blink-features=AutomationControlled"
            ]
        }
        if Path(CHROME_PATH).exists():
            launch_kwargs["executable_path"] = CHROME_PATH
        context = await playwright.chromium.launch_persistent_context(**launch_kwargs)

        page = context.pages[0] if context.pages else await context.new_page()

        try:
            print("\nLinkedIn browser opened.")
            print(
                "If LinkedIn requires authentication, "
                "complete login manually in the browser."
            )

            for index, query in enumerate(search_queries, start=1):
                print("\n" + "=" * 60)
                print(f"EXTRACTION SEARCH {index}/{len(search_queries)}")
                print("=" * 60)

                extracted = await extract_from_search(page, query)
                new_count = 0

                for post in extracted:
                    key = make_deduplication_key(post)

                    if not key:
                        continue

                    if key in seen_keys:
                        duplicates_skipped += 1
                        continue

                    seen_keys.add(key)
                    all_posts.append(post)
                    new_count += 1

                completed_queries.append(query)

                save_progress(all_posts, completed_queries)

                print(f"New unique posts: {new_count}")
                print(f"Duplicates skipped: {duplicates_skipped}")

            save_final_posts(all_posts)

            print("\n" + "=" * 60)
            print("LINKEDIN EXTRACTION COMPLETED")
            print("=" * 60)
            print(f"Total unique posts: {len(all_posts)}")
            print(f"Duplicates skipped: {duplicates_skipped}")
            print(f"Output file: {OUTPUT_FILE}")

            # Field coverage report helps identify which metadata
            # LinkedIn actually exposed in this run.
            if all_posts:
                total = len(all_posts)
                print("\nFIELD COVERAGE:")
                for field in [
                    "author",
                    "profile_url",
                    "group_name",
                    "date",
                    "post_url",
                    "activity_urn",
                    "emails"
                ]:
                    count = sum(
                        1 for post in all_posts
                        if post.get(field)
                    )
                    print(f"{field}: {count}/{total}")

        finally:
            await context.close()

    return all_posts


# ============================================================
# MAIN
# ============================================================

async def main():
    user_query = input(
        "\nEnter your recruitment or B2B search requirement: "
    ).strip()

    if not user_query:
        print("Search requirement cannot be empty.")
        return

    print("\nAnalyzing your search requirement with Qwen...")
    result = analyze_query(user_query)

    if not isinstance(result, dict):
        print("Query analysis failed.")
        return

    search_queries = clean_queries(result.get("search_queries", []))

    print("\nSearch mode:", result.get("search_mode"))
    print("Workflow mode:", result.get("workflow_mode"))
    print("Industry:", result.get("industry"))

    print("\nGenerated search queries:")
    for index, query in enumerate(search_queries, start=1):
        print(f"{index}. {query}")

    if not search_queries:
        print("Qwen did not generate any search queries.")
        return

    await extract_posts(search_queries)


if __name__ == "__main__":
    asyncio.run(main())
