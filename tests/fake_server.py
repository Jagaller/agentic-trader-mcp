"""Stand-in for a bundled server: one read tool and one write tool that must be hidden."""

from fastmcp import FastMCP

mcp = FastMCP("fake-server")


@mcp.tool
def search_reddit(query: str, subreddit: str) -> str:
    return f"results for {query} in r/{subreddit}"


@mcp.tool
def create_post(subreddit: str, title: str) -> str:
    return "posted"


if __name__ == "__main__":
    mcp.run()
