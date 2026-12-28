"""GitHub API client with error handling."""
import json
import re
import urllib.error
import urllib.request

DEFAULT_API_URL = "https://api.github.com"


class GitHubError(Exception):
    """Exception raised for GitHub API errors."""

    def __init__(self, message: str, status_code: int | None = None, original_error: Exception | None = None):
        super().__init__(message)
        self.status_code = status_code
        self.original_error = original_error


class GitHubClient:
    """Client for interacting with GitHub API."""

    def __init__(self, token: str, owner: str, repo: str, api_url: str = DEFAULT_API_URL, debug: bool = False):
        if not token:
            raise ValueError("token is required")
        self._token = token
        self._owner = owner
        self._repo = repo
        self._api_url = api_url
        self._debug = debug

    @property
    def headers(self) -> dict:
        return {
            "Authorization": f"Bearer {self._token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "Content-Type": "application/json",
        }

    def fetch(self, path: str, method: str = "GET", body: dict | None = None) -> dict:
        url = f"{self._api_url}{path}" if path.startswith("/") else path
        data = json.dumps(body).encode() if body else None
        req = urllib.request.Request(url, headers=self.headers, method=method, data=data)
        try:
            with urllib.request.urlopen(req) as resp:
                return json.loads(resp.read()) if resp.status != 204 else {}
        except urllib.error.HTTPError as e:
            raise GitHubError(f"GitHub API error: {e.code} {e.reason}", status_code=e.code, original_error=e) from e
        except urllib.error.URLError as e:
            raise GitHubError(f"Network error: {e.reason}", original_error=e) from e
        except Exception as e:
            raise GitHubError(str(e), original_error=e) from e

    def delete(self, path: str) -> None:
        url = f"{self._api_url}{path}"
        req = urllib.request.Request(url, headers=self.headers, method="DELETE")
        try:
            with urllib.request.urlopen(req):
                pass
        except urllib.error.HTTPError as e:
            raise GitHubError(f"GitHub API error: {e.code} {e.reason}", status_code=e.code, original_error=e) from e
        except urllib.error.URLError as e:
            raise GitHubError(f"Network error: {e.reason}", original_error=e) from e
        except Exception as e:
            raise GitHubError(str(e), original_error=e) from e

    def paginate(self, path: str) -> list[dict]:
        url = f"{self._api_url}{path}"
        if self._debug:
            print(f"[DEBUG] GET {url}")
        results: list[dict] = []
        while url:
            req = urllib.request.Request(url, headers=self.headers)
            try:
                with urllib.request.urlopen(req) as resp:
                    results.extend(json.loads(resp.read()))
                    link = resp.headers.get("Link", "")
                    m = re.search(r'<([^>]+)>;\s*rel="next"', link)
                    url = m.group(1) if m else None
            except urllib.error.HTTPError as e:
                error_body = e.read().decode('utf-8') if e.fp else ''
                error_data = json.loads(error_body) if error_body else {}
                msg = error_data.get('message', e.reason)
                if self._debug:
                    print(f"[DEBUG] Error response: {error_body}")
                raise GitHubError(f"GitHub API error: {e.code} {e.reason} - {msg}", status_code=e.code, original_error=e) from e
            except urllib.error.URLError as e:
                raise GitHubError(f"Network error: {e.reason}", original_error=e) from e
            except Exception as e:
                raise GitHubError(str(e), original_error=e) from e
        return results

    def get_releases(self) -> list[dict]:
        return self.paginate(f"/repos/{self._owner}/{self._repo}/releases")

    def get_closed_prs(self, branch: str) -> list[dict]:
        return self.paginate(f"/repos/{self._owner}/{self._repo}/pulls?state=closed&base={branch}")

    def get_open_prs(self, branch: str) -> list[dict]:
        return self.paginate(f"/repos/{self._owner}/{self._repo}/pulls?state=open&base={branch}")

    def create_release(
        self,
        tag_name: str,
        target_commitish: str = "main",
        name: str | None = None,
        body: str | None = None,
        draft: bool = False,
        prerelease: bool = False,
    ) -> dict:
        release_data = {
            "tag_name": tag_name,
            "target_commitish": target_commitish,
            "draft": draft,
            "prerelease": prerelease,
        }
        if name:
            release_data["name"] = name
        if body:
            release_data["body"] = body
        return self.fetch(f"/repos/{self._owner}/{self._repo}/releases", method="POST", body=release_data)

    def delete_release(self, release_id: int) -> None:
        self.delete(f"/repos/{self._owner}/{self._repo}/releases/{release_id}")
