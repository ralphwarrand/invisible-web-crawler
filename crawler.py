import os
import pickle
from collections import deque
import logging
import networkx as nx
from github import Github, GithubException, RateLimitExceededException
from parsers import parse_manifest
import requests
import time
from datetime import datetime, timedelta
from urllib.parse import urlparse
import json
import threading
import concurrent.futures
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

logger = logging.getLogger(__name__)

class DependencyCrawler:
    def __init__(self, token, cache_file="crawler_state.pkl", primary_language_only=False, ignore_tools=False, streamer=None):
        # Disable internal retry so we can handle RateLimitExceededException ourselves and update UI
        self.github = Github(token, pool_size=100, retry=0) if token else Github(pool_size=100, retry=0)
        self.cache_file = cache_file
        self.streamer = streamer
        self.graph = nx.DiGraph()
        self.visited = set()
        self.queue = deque()
        self.requests_made = 0
        self.no_manifest_repos = []
        self.unresolved_packages = []
        self.start_time = time.time()

        self.lock = threading.RLock() # Re-entrant lock for thread safety
        self.pause_event = threading.Event()
        self.pause_event.set() # Start unpaused
        self.running = True # Control flag for main loop
        self.primary_language_only = primary_language_only
        self.ignore_tools = ignore_tools
        
        # Rate Limit State
        self.rate_limit_reset_time = None
        self.is_rate_limited = False
        
        # Ensure output directory exists
        if not os.path.exists("output"):
            os.makedirs("output")
            
        self.package_cache_file = os.path.join("output", "package_cache.json")
        self.package_cache_file = os.path.join("output", "package_cache.json")
        self.package_cache = {}
        
        self.errors = []
        self.unsupported_languages = {}
        
        # Languages we support (have parsers for)
        # Restricted to Package-Managed Ecosystems (NPM, PyPI) as per new methodology
        self.SUPPORTED_LANGUAGES = {
            'Python', 'JavaScript', 'TypeScript', 'Rust'
        }
        

        self.executor = concurrent.futures.ThreadPoolExecutor(max_workers=100)
        
        # Handle cache file path
        if cache_file == "crawler_state.pkl":
            self.cache_file = os.path.join("output", "crawler_state.pkl")
        else:
            # If it's just a filename, put it in output
            if os.path.dirname(cache_file) == "":
                self.cache_file = os.path.join("output", cache_file)
            else:
                self.cache_file = cache_file
                
        # Setup requests session with retry
        self.session = requests.Session()
        retry_strategy = Retry(
            total=3,
            backoff_factor=1,
            status_forcelist=[429, 500, 502, 503, 504],
            allowed_methods=["HEAD", "GET", "OPTIONS"]
        )
        adapter = HTTPAdapter(max_retries=retry_strategy, pool_connections=100, pool_maxsize=100)
        self.session.mount("https://", adapter)
        self.session.mount("http://", adapter)
                
        print(f"DEBUG: Cache File: {self.cache_file}")
        print(f"DEBUG: Package Cache File: {self.package_cache_file}")
            
        self.load_state()
        self.load_package_cache()
        
    def log_error(self, repo_name, error_type, message):
        error_entry = {
            "timestamp": datetime.now().isoformat(),
            "repo": repo_name,
            "type": error_type,
            "message": str(message)
        }
        with self.lock:
            self.errors.append(error_entry)
        logger.error(f"[{error_type}] {repo_name}: {message}")
        
    def load_package_cache(self):
        if os.path.exists(self.package_cache_file):
            try:
                with open(self.package_cache_file, "r") as f:
                    self.package_cache = json.load(f)
            except Exception as e:
                logger.warning(f"Failed to load package cache: {e}")

    def save_package_cache(self):
        try:
            # Atomic write
            temp_file = self.package_cache_file + ".tmp"
            with open(temp_file, "w") as f:
                json.dump(self.package_cache, f)
            os.replace(temp_file, self.package_cache_file)
        except Exception as e:
            logger.warning(f"Failed to save package cache: {e}")

    def save_state(self):
        try:
            state = {
                "graph": self.graph,
                "visited": self.visited,
                "queue": self.queue,
                "errors": self.errors,
                "no_manifest_repos": self.no_manifest_repos,
                "unresolved_packages": self.unresolved_packages,
                "unsupported_languages": self.unsupported_languages
            }
            # Atomic write to prevent corruption
            temp_file = self.cache_file + ".tmp"
            with open(temp_file, "wb") as f:
                pickle.dump(state, f)
            os.replace(temp_file, self.cache_file)
            
            # Save errors to JSON
            try:
                with open(os.path.join("output", "crawl_errors.json"), "w") as f:
                    json.dump(self.errors, f, indent=2)
            except Exception as e:
                logger.warning(f"Failed to save error log: {e}")

            # Save no_manifest_repos to JSON
            try:
                with open(os.path.join("output", "no_manifest_repos.json"), "w") as f:
                    json.dump(self.no_manifest_repos, f, indent=2)
            except Exception as e:
                logger.warning(f"Failed to save no_manifest_repos log: {e}")

            # Save unresolved_packages to JSON
            try:
                with open(os.path.join("output", "unresolved_packages.json"), "w") as f:
                    json.dump(self.unresolved_packages, f, indent=2)
            except Exception as e:
                logger.warning(f"Failed to save unresolved_packages log: {e}")

            # Save unsupported_languages to JSON
            try:
                with open(os.path.join("output", "unsupported_languages.json"), "w") as f:
                    json.dump(self.unsupported_languages, f, indent=2)
            except Exception as e:
                logger.warning(f"Failed to save unsupported_languages log: {e}")
                
            logger.info(f"State saved to {self.cache_file}")
        except Exception as e:
            logger.error(f"Failed to save state: {e}")

    def _increment_requests(self, n=1):
        with self.lock:
            self.requests_made += n

    def load_state(self):
        if os.path.exists(self.cache_file):
            try:
                with open(self.cache_file, "rb") as f:
                    state = pickle.load(f)
                    self.graph = state["graph"]
                    self.visited = state["visited"]
                    self.queue = state["queue"]
                    self.errors = state.get("errors", [])
                    self.no_manifest_repos = state.get("no_manifest_repos", [])
                    self.unresolved_packages = state.get("unresolved_packages", [])
                    self.unsupported_languages = state.get("unsupported_languages", {})
                print(f"DEBUG: Resumed state from {self.cache_file}. Graph nodes: {self.graph.number_of_nodes()}")
                logger.info(f"Resumed state from {self.cache_file}. Queue size: {len(self.queue)}")
            except Exception as e:
                print(f"DEBUG: Failed to load state: {e}")
                logger.error(f"Failed to load state: {e}")
        else:
            print(f"DEBUG: No cache file found at {self.cache_file}")

    def crawl(self, seeds, max_depth=2, update_callback=None):
        # Initialize queue with seeds if empty (i.e., not resuming or queue exhausted)
        # Only add seeds that haven't been visited if we are starting fresh
        if not self.queue:
            # Starting a new crawl phase (or fresh start)
            # Reset error/stat lists to avoid stale data from previous finished runs
            self.unresolved_packages = []
            self.unsupported_languages = {}
            self.errors = []
            self.no_manifest_repos = []
            
            for seed in seeds:
                repo_name = self._normalize_repo_name(seed)
                if repo_name not in self.visited:
                    self.queue.append((repo_name, 0))
            
            # Force save state to clear output files on disk immediately
            self.save_state()
        
        try:
            while self.queue and self.running:
                # Check for pause
                if not self.pause_event.is_set():
                    time.sleep(0.5)
                    continue

                repo_name, current_depth = self.queue.popleft()
                
                if repo_name in self.visited:
                    continue
                
                # Save state periodically
                if len(self.visited) % 10 == 0:
                    self.save_state()
                
                if update_callback:
                    update_callback(self.graph)

                try:
                    self._process_node(repo_name, current_depth, max_depth)
                except (RateLimitExceededException, GithubException) as e:
                    # Check if it's a rate limit error (Status 403)
                    is_rate_limit = False
                    if isinstance(e, RateLimitExceededException):
                        is_rate_limit = True
                    elif isinstance(e, GithubException) and e.status == 403:
                        # Check message content just to be sure, or assume 403 is likely rate limit or forbidden
                        # But "API rate limit exceeded" is the key
                        # Robust check: look at data dict OR string representation
                        error_msg = ""
                        if isinstance(e.data, dict):
                            error_msg = e.data.get("message", "")
                        
                        if not error_msg:
                            error_msg = str(e)
                            
                        if "rate limit" in error_msg.lower():
                            is_rate_limit = True
                    
                    if is_rate_limit:
                        reset_time = None
                        
                        # 1. Try to get reset time from headers (Best/Cheapest way)
                        if hasattr(e, 'headers') and e.headers:
                            reset_timestamp = e.headers.get("X-RateLimit-Reset") or e.headers.get("x-ratelimit-reset")
                            if reset_timestamp:
                                try:
                                    reset_time = datetime.fromtimestamp(float(reset_timestamp))
                                    logger.info(f"Got reset time from headers: {reset_time}")
                                except Exception as parse_err:
                                    logger.warning(f"Failed to parse reset header: {parse_err}")

                        # 2. If headers failed, try API (Costly, might fail)
                        if not reset_time:
                            try:
                                rate_limit = self.github.get_rate_limit()
                                # Handle different PyGithub versions/objects
                                if hasattr(rate_limit, 'core'):
                                    reset_time = rate_limit.core.reset
                                elif hasattr(rate_limit, 'rate'):
                                    reset_time = rate_limit.rate.reset
                                else:
                                    # Try dictionary access if it's a dict
                                    reset_time = rate_limit.get('rate', {}).get('reset')
                            except Exception as api_err:
                                logger.warning(f"Failed to fetch rate limit from API: {api_err}")

                        # 3. Fallback
                        if not reset_time:
                            # Default to 1 hour from now
                            reset_time = datetime.now() + timedelta(hours=1)
                            logger.warning("Could not determine reset time, defaulting to 1 hour wait.")

                        # Ensure 'now' is defined and timezone-aware if needed
                        now = datetime.now(reset_time.tzinfo) if reset_time.tzinfo else datetime.now()
                        
                        sleep_time = (reset_time - now).total_seconds() + 10 # Add buffer
                        if sleep_time < 0: sleep_time = 60 # Minimum sleep if calc is wrong
                        
                        logger.warning(f"Rate limit exceeded! Sleeping for {sleep_time:.0f} seconds until {reset_time}")
                        
                        self.is_rate_limited = True
                        self.rate_limit_reset_time = reset_time
                        
                        # Push back to queue to retry
                        self.queue.appendleft((repo_name, current_depth))
                        if repo_name in self.visited:
                            self.visited.remove(repo_name) # Allow retry
                        
                        time.sleep(sleep_time)
                        self.is_rate_limited = False
                        self.rate_limit_reset_time = None
                        logger.info("Resuming crawl...")
                    else:
                        # Re-raise if it's a different GithubException (e.g. 404 Not Found)
                        self.log_error(repo_name, "GithubError", str(e))
                        logger.error(f"GitHub Error accessing {repo_name}: {e}")
                except Exception as e:
                    self.log_error(repo_name, "ProcessingError", str(e))
                    logger.error(f"Error processing {repo_name}: {e}")
                    # Don't raise, just skip this node and continue
                    continue
                
        except KeyboardInterrupt:
            logger.info("Crawl interrupted by user. Saving state...")
            self.save_state()
            raise
        except Exception as e:
            logger.error(f"Unexpected error during crawl: {e}")
            self.save_state()
            raise

        # Final save
        self.save_state()
        return self.graph

    def _process_node(self, repo_name, current_depth, max_depth):
        if current_depth > max_depth:
            return

        self.visited.add(repo_name)
        logger.info(f"Crawling {repo_name} at depth {current_depth}")
        
        if True: # try removed to let exceptions bubble up
            repo = self.github.get_repo(repo_name)
            self._increment_requests()
            
            # Collect metadata
            # Use updated_at to save an API call (get_commits is expensive)
            last_commit = repo.updated_at
            
            # Get languages
            self._increment_requests()
            languages = repo.get_languages()
            
            # Track unsupported languages
            primary_lang = None
            if languages:
                # Find primary language (max bytes)
                primary_lang = max(languages.items(), key=lambda x: x[1])[0]
                
                for lang in languages:
                    if lang not in self.SUPPORTED_LANGUAGES:
                        with self.lock:
                            self.unsupported_languages[lang] = self.unsupported_languages.get(lang, 0) + 1

            # Get contributors count (can be slow, but totalCount is usually efficient)
            self._increment_requests()
            try:
                contributors_count = repo.get_contributors().totalCount
            except Exception:
                contributors_count = 0
            
            with self.lock:
                self.graph.add_node(repo_name, 
                                    type="repo", 
                                    last_commit=last_commit.isoformat(),
                                    stars=repo.stargazers_count,
                                    forks=repo.forks_count,
                                    watchers=repo.subscribers_count,
                                    contributors=contributors_count,

                                    languages=languages,
                                    primary_language=primary_lang,
                                    depth=current_depth)
                if self.streamer:
                    self.streamer.add_node(repo_name, 
                                        type="repo", 
                                        last_commit=last_commit.isoformat(),
                                        stars=repo.stargazers_count,
                                        forks=repo.forks_count,
                                        watchers=repo.subscribers_count,
                                        contributors=contributors_count,

                                        languages=languages,
                                        primary_language=primary_lang,
                                        depth=current_depth)
            
            if current_depth == max_depth:
                return

            # Check if Primary Language is supported
            # If not, treat as Terminal Node (no further sampling)
            if primary_lang and primary_lang not in self.SUPPORTED_LANGUAGES:
                logger.info(f"  [Terminal Node] {repo_name} (Primary: {primary_lang}) - Skipping dependencies.")
                return

            # Strict Ecosystem Check (via ...)
            # Ensure language matches the ecosystem it was found through
            node_data = self.graph.nodes[repo_name]
            ecosystem = node_data.get('ecosystem')
            
            if ecosystem:
                is_valid = True
                if ecosystem == 'npm' and primary_lang not in ['JavaScript', 'TypeScript']:
                    is_valid = False
                elif ecosystem == 'pypi' and primary_lang != 'Python':
                    is_valid = False
                elif ecosystem == 'cargo' and primary_lang != 'Rust':
                    is_valid = False
                
                if not is_valid:
                    logger.info(f"  [Excluded] {repo_name} (Primary: {primary_lang}) - Mismatch with ecosystem {ecosystem}.")
                    return

            # Define all possible manifests and their package types
            all_manifests = {
                'requirements.txt': 'pypi',
                'setup.py': 'pypi',
                'pyproject.toml': 'pypi',
                'package.json': 'npm',
                'Cargo.toml': 'cargo',
                'Cargo.lock': 'cargo',
                'pom.xml': 'maven',
                'go.mod': 'go',
                'conanfile.txt': 'cpp',
                'vcpkg.json': 'cpp',
                'CMakeLists.txt': 'cpp',
                'configure': 'cpp',
                'build.gradle': 'maven',
                'build.gradle.kts': 'maven',
                'build.sbt': 'maven',
                'wscript': 'cpp',
                'build.xml': 'maven',
                '.gitmodules': 'git'
            }
            
            manifests_to_check = all_manifests.copy()
            
            # Filter by Primary Language if requested
            if self.primary_language_only and languages:
                # Get top language
                top_lang = max(languages.items(), key=lambda x: x[1])[0] if languages else None
                
                if top_lang:
                    # Map languages to manifests
                    lang_map = {
                        'Python': ['requirements.txt', 'setup.py', 'pyproject.toml'],
                        'JavaScript': ['package.json'],
                        'TypeScript': ['package.json'],
                        'Rust': ['Cargo.toml', 'Cargo.lock'],
                        'Java': ['pom.xml'],
                        'Go': ['go.mod'],
                        'C++': ['conanfile.txt', 'vcpkg.json', 'CMakeLists.txt', '.gitmodules'],
                        'C': ['conanfile.txt', 'vcpkg.json', 'CMakeLists.txt', '.gitmodules']
                    }
                    
                    allowed_files = lang_map.get(top_lang, [])
                    if allowed_files:
                        manifests_to_check = {k: v for k, v in all_manifests.items() if k in allowed_files}
                        logger.info(f"  [Primary Lang: {top_lang}] Checking only: {list(manifests_to_check.keys())}")
                    else:
                        logger.info(f"  [Primary Lang: {top_lang}] No specific manifests mapped, checking all.")

            # Find and parse manifests
            dependencies = self._get_dependencies(repo, manifests_to_check)
            
            new_nodes = []
            new_edges = []
            
            # Use global executor for resolution
            future_to_dep = {}
            try:
                future_to_dep = {
                    self.executor.submit(self._resolve_package_to_repo, dep_name, dep_type): (dep_name, dep_type)
                    for dep_name, dep_type in dependencies
                }
            except RuntimeError:
                logger.warning("Executor shutdown, skipping dependency resolution.")
                return
            
            for future in concurrent.futures.as_completed(future_to_dep):
                dep_name, dep_type = future_to_dep[future]
                try:
                    dep_repo = future.result()
                    if dep_repo:
                        dep_repo = self._normalize_repo_name(dep_repo)
                        if dep_repo != repo_name:
                            new_edges.append((repo_name, dep_repo, {"weight": 1.0}))
                            if dep_repo not in self.visited:
                                # We can't modify queue safely here if we were fully async, 
                                # but we are in the main loop's thread, just waiting for results.
                                # So appending to queue is safe after the wait.
                                self.queue.append((dep_repo, current_depth + 1))
                                
                                # Tag the node with the ecosystem it was found through
                                if not self.graph.has_node(dep_repo):
                                    self.graph.add_node(dep_repo, ecosystem=dep_type)
                                else:
                                    # If it exists, we might want to ensure it has an ecosystem tag if missing
                                    if 'ecosystem' not in self.graph.nodes[dep_repo]:
                                        self.graph.nodes[dep_repo]['ecosystem'] = dep_type
                                        if self.streamer:
                                            self.streamer.add_node(dep_repo, ecosystem=dep_type)
                                        
                                logger.info(f"    Added to queue: {dep_repo} (depth {current_depth + 1})")
                            else:
                                logger.debug(f"    Skipping visited: {dep_repo}")
                        else:
                            logger.debug(f"    Skipping self-loop: {dep_repo}")
                    else:
                        # Add as a leaf node
                        new_nodes.append((dep_name, {"type": "package", "depth": current_depth+1}))
                        new_edges.append((repo_name, dep_name, {"weight": 1.0}))
                        logger.debug(f"    Added leaf package: {dep_name}")
                except Exception as exc:
                    self.log_error(dep_name, "DependencyResolutionError", str(exc))
                    logger.error(f"Dependency resolution failed for {dep_name}: {exc}")

            # Update graph in bulk (thread-safeish since we are linear here)
            with self.lock:
                self.graph.add_nodes_from(new_nodes)
                self.graph.add_edges_from(new_edges)
                
                if self.streamer:
                    for n, attrs in new_nodes:
                        self.streamer.add_node(n, **attrs)
                    for u, v, attrs in new_edges:
                        self.streamer.add_edge(u, v, **attrs)

    def _get_dependencies(self, repo, manifests):
        dependencies = set()
        
        def fetch_manifest(filename, dtype):
            try:
                self._increment_requests()
                content = repo.get_contents(filename).decoded_content.decode('utf-8')
                # Pass include_dev=not self.ignore_tools
                deps = parse_manifest(content, filename, include_dev=not self.ignore_tools)
                logger.info(f"    {filename}: Found {len(deps)} raw dependencies")
                return deps, dtype, True # True = Found
            except GithubException as e:
                if e.status != 404:
                    self.log_error(repo.full_name, "ManifestFetchError", f"{filename}: {e.status}")
                    logger.warning(f"    {filename}: Github Error {e.status}")
                return [], dtype, False # False = Not Found (or error)
            except Exception as e:
                self.log_error(repo.full_name, "ManifestParseError", f"{filename}: {e}")
                logger.error(f"    {filename}: Parse Error: {e}")
                return [], dtype, False
        
        future_to_file = {}
        try:
            future_to_file = {
                self.executor.submit(fetch_manifest, fname, dtype): fname 
                for fname, dtype in manifests.items()
            }
        except RuntimeError:
            logger.warning("Executor shutdown, skipping manifest fetch.")
            return set()
        
        found_any_manifest = False
        
        for future in concurrent.futures.as_completed(future_to_file):
            try:
                deps, dtype, found = future.result()
                if found:
                    found_any_manifest = True
                for dep in deps:
                    dependencies.add((dep, dtype))
            except Exception as e:
                logger.error(f"    Future Error: {e}")
        
        # If we checked for manifests but found none
        if manifests and not found_any_manifest:
            with self.lock:
                self.no_manifest_repos.append(repo.full_name)
            logger.info(f"    No manifests found for {repo.full_name}")
                    
        return dependencies

    def _make_request_with_retries(self, url, headers=None, max_retries=3):
        """Helper to make HTTP requests using the session with built-in retry."""
        try:
            resp = self.session.get(url, headers=headers, timeout=10)
            return resp
        except Exception as e:
            logger.warning(f"Request failed: {url} ({e})")
            return None

    def _resolve_package_to_repo(self, package_name, package_type):
        # Check cache first
        cache_key = f"{package_type}:{package_name}"
        with self.lock:
            if cache_key in self.package_cache:
                return self.package_cache[cache_key]

        repo_url = None
        
        try:
            if package_type == "npm":
                self._increment_requests()
                resp = self._make_request_with_retries(f"https://registry.npmjs.org/{package_name}")
                
                if resp and resp.status_code == 200:
                    data = resp.json()
                    repo_data = data.get('repository', {})
                    if isinstance(repo_data, str):
                        repo_url = repo_data
                    else:
                        repo_url = repo_data.get('url')
            
            elif package_type == "pypi":
                self._increment_requests()
                resp = self._make_request_with_retries(f"https://pypi.org/pypi/{package_name}/json")
                if resp and resp.status_code == 200:
                    data = resp.json()
                    info = data.get('info', {})
                    # Check project_urls
                    urls = info.get('project_urls') or {}
                    # Try common keys for source code
                    repo_url = (
                        urls.get('Source') or 
                        urls.get('Code') or 
                        urls.get('Source Code') or
                        urls.get('Project Code') or
                        urls.get('Homepage') or
                        urls.get('Bug Tracker') or
                        urls.get('Tracker')
                    )
                    # Fallback to home_page if it looks like github
                    if not repo_url:
                        repo_url = info.get('home_page')
            
            elif package_type == "cargo":
                self._increment_requests()
                # Crates.io requires user agent
                headers = {'User-Agent': 'Invisible-Web-Crawler (bot)'}
                resp = self._make_request_with_retries(f"https://crates.io/api/v1/crates/{package_name}", headers=headers)
                if resp and resp.status_code == 200:
                    data = resp.json()
                    repo_url = data.get('crate', {}).get('repository')

            elif package_type == "go":
                # Go modules are often direct URLs
                # e.g. github.com/user/repo
                if "github.com" in package_name:
                    return package_name # It's already a repo path mostly
                # Could query proxy.golang.org but often not needed for GitHub repos
                
            elif package_type == "maven":
                self._increment_requests()
                # Try to find SCM info from Maven Central
                # package_name is "group:artifact"
                if ":" in package_name:
                    g, a = package_name.split(":", 1)
                    resp = self._make_request_with_retries(f"https://search.maven.org/solrsearch/select?q=g:{g}+AND+a:{a}&rows=1&wt=json")
                    if resp and resp.status_code == 200:
                        data = resp.json()
                        if data['response']['docs']:
                            pass

            elif package_type == "cpp":
                # C++ packages are hard to resolve to a single repo URL automatically
                # because they often map to system libraries or arbitrary URLs.
                # Heuristic: If it looks like "owner/repo", use it.
                if "/" in package_name and not " " in package_name:
                     return package_name
                # Otherwise, we just leave it as a package node (leaf)
                pass
                
            elif package_type == "git":
                # .gitmodules dependencies are usually URLs or paths
                # If it's a URL, we already extracted owner/repo in parser
                # If it's just a name, we might not be able to resolve it easily without the URL
                # But our parser returns "owner/repo" if possible.
                if "/" in package_name and not " " in package_name:
                    return package_name
                # If it's a full URL that parser didn't clean (unlikely with current parser), try to clean it
                if "github.com" in package_name:
                     parts = package_name.split("github.com/")[-1].replace(".git", "").split("/")
                     if len(parts) >= 2:
                         return f"{parts[0]}/{parts[1]}"
                return package_name # Treat as resolved if it's a git url/path we can't parse further? Or leaf?
                # Let's return it so it adds a node, even if not a perfect repo match


        except Exception as e:
            logger.warning(f"Failed to resolve {package_name} ({package_type}): {e}")

        result = None
        if repo_url and "github.com" in repo_url:
            # Extract owner/repo
            parsed = urlparse(repo_url)
            path_parts = parsed.path.strip('/').split('/')
            if len(path_parts) >= 2:
                result = f"{path_parts[0]}/{path_parts[1]}"
        
        # If we couldn't resolve it but it looks like a GitHub URL (common in Go)
        if not result and package_type == "go" and "github.com" in package_name:
             parts = package_name.split("github.com/")
             if len(parts) > 1:
                 sub = parts[1].split("/")
                 if len(sub) >= 2:
                     result = f"{sub[0]}/{sub[1]}"
        
        if result:
            with self.lock:
                self.package_cache[cache_key] = result
        else:
            # Log unresolved package
            entry = {"package": package_name, "type": package_type}
            with self.lock:
                # Avoid duplicates (simple check)
                if entry not in self.unresolved_packages:
                    self.unresolved_packages.append(entry)
                
        return result

        if name.endswith(".git"):
            name = name[:-4]
        return name

    def _normalize_repo_name(self, name):
        name = name.strip()
        # Handle git+ prefix (common in npm)
        if name.startswith("git+"):
            name = name[4:]
        
        # Handle various protocols
        if name.startswith("https://github.com/"):
            name = name.replace("https://github.com/", "")
        elif name.startswith("http://github.com/"):
            name = name.replace("http://github.com/", "")
        elif name.startswith("git://github.com/"):
            name = name.replace("git://github.com/", "")
        elif name.startswith("github.com/"):
            name = name.replace("github.com/", "")
            
        if name.endswith(".git"):
            name = name[:-4]
            
        # Remove trailing slashes
        name = name.rstrip("/")
        
        return name

    def stop(self):
        """Stops the crawler and shuts down the executor."""
        logger.info("Stopping crawler...")
        self.running = False # Signal loop to stop
        self.pause_event.set() # Ensure we don't get stuck in pause
        # self.queue.clear() # DO NOT CLEAR QUEUE - we want to save it!
        self.executor.shutdown(wait=False, cancel_futures=True)
        logger.info("Crawler stopped.")
