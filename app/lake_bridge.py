"""Private network boundary for RoleQuarry and its opaque TLS relay."""

import asyncio
import ipaddress
import os

_LAN = tuple(
    map(
        ipaddress.ip_network,
        (
            "10.0.0.0/8",
            "172.16.0.0/12",
            "192.168.0.0/16",
            "127.0.0.0/8",
            "::1/128",
        ),
    )
)


def lan_peer(peer):
    """Check the actual socket address, including at the first hop of the relay."""
    if not peer:
        return False
    try:
        ip = ipaddress.ip_address(peer[0])
    except (ValueError, TypeError, IndexError):
        return False
    return any(ip in network for network in _LAN)


async def pipe(src, dst):
    while chunk := await asyncio.wait_for(src.read(65536), 180):
        dst.write(chunk)
        await dst.drain()


async def forward(client, reply):
    tasks = []
    server = None
    try:
        if not lan_peer(reply.get_extra_info("peername")):
            return
        peer, server = await asyncio.wait_for(
            asyncio.open_connection(os.environ["LAKE_ADDRESS"], 8139), 8
        )
        tasks = [asyncio.create_task(pipe(client, server)), asyncio.create_task(pipe(peer, reply))]
        await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
    except (OSError, TimeoutError):
        pass
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        if server:
            server.close()
        reply.close()


async def main():
    async with await asyncio.start_server(forward, "0.0.0.0", 8443) as service:
        await service.serve_forever()


if __name__ == "__main__":
    asyncio.run(main())
