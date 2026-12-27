"""Run inside the built WebAI2API image; exercise its actual browser launcher."""
import asyncio

import curl_cffi

from app.services.browser.runtime.playwright_runtime import PlaywrightChromiumRuntime


async def main():
    runtime = PlaywrightChromiumRuntime(headless=True)
    await runtime.start()
    browser = None
    try:
        browser = await runtime.launch_browser()
        context = await browser.new_context()
        page = await context.new_page()
        await page.goto("data:text/html,<title>DiAB</title><script>window.answer=6*7</script>")
        assert await page.title() == "DiAB"
        assert await page.evaluate("window.answer") == 42
        await context.close()
        print("WebAI2API launcher, Chromium and JavaScript: OK; curl_cffi", curl_cffi.__version__)
    finally:
        if browser:
            await runtime.close_browser(browser, "smoke-test")
        await runtime.stop()


asyncio.run(main())
