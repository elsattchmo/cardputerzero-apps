import asyncio


async def until(pred, timeout=10, step=0.02):
    """Poll pred() until true; AssertionError after timeout s. Deadlines, not sleeps, so load can't flake a test."""
    loop = asyncio.get_running_loop()
    end = loop.time() + timeout
    while not pred():
        if loop.time() > end:
            raise AssertionError("timed out waiting for condition")
        await asyncio.sleep(step)
