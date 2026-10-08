"""Signing in inside discovery's own page (sites that keep the sign-in only in the open page)."""
from __future__ import annotations


async def sign_in_here(page, recorded: dict, guard) -> tuple[bool, str]:
    """The recorded steps in this page. Discovery blocks data-sending requests; the login's own requests are let through
    while it signs in, then the block is back."""
    from app.services.login_recording import sign_in_on_page

    await page.unroute("**/*", guard)
    try:
        return await sign_in_on_page(page, recorded)
    except Exception as exc:
        return False, f"signing in in the page failed: {str(exc).splitlines()[0][:120]}"
    finally:
        await page.route("**/*", guard)
