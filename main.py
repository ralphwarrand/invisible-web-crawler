import argparse
import os
import time
import threading
import sys
from datetime import datetime
from crawler import DependencyCrawler
from analyzer import Analyzer
from gephi_streamer import GephiStreamer
import logging
import shutil
import json

def print_status(crawler, max_depth, is_paused=False):
    elapsed = time.time() - crawler.start_time
    rps = crawler.requests_made / elapsed if elapsed > 0 else 0
    queue_size = len(crawler.queue)
    visited_size = len(crawler.visited)
    
    status_str = "Running"
    if is_paused:
        status_str = "Paused"
    elif crawler.is_rate_limited:
        wait_seconds = 0
        if crawler.rate_limit_reset_time:
            now = datetime.now(crawler.rate_limit_reset_time.tzinfo)
            wait_seconds = max(0, (crawler.rate_limit_reset_time - now).total_seconds())
        status_str = f"Rate Limited ({wait_seconds:.0f}s)"
        
    status_msg = (f"Nodes: {crawler.graph.number_of_nodes()} | Edges: {crawler.graph.number_of_edges()} | "
                  f"Queue: {queue_size} | Visited: {visited_size} | RPS: {rps:.2f} | Max Depth: {max_depth} | "
                  f"Status: {status_str}")
        
    # Pad with spaces to clear previous line
    status_msg = f"\r{status_msg:<120}"
    sys.stdout.write(status_msg)
    sys.stdout.flush()

def main():
    parser = argparse.ArgumentParser(description="Invisible Web Crawler: Map GitHub Dependency Networks")
    parser.add_argument("--token", help="GitHub API Token", required=False)
    parser.add_argument("--seeds", nargs="+", help="List of seed repositories (e.g., owner/repo)", required=False)
    parser.add_argument("--seeds-file", help="Path to a file containing seed repositories (one per line)", required=False)
    parser.add_argument("--depth", type=int, default=3, help="Crawling depth")
    parser.add_argument("--stream-to-gephi", action="store_true", help="Enable real-time streaming to Gephi")
    parser.add_argument("--gephi-workspace", default="workspace1", help="Gephi workspace name (default: workspace1)")
    parser.add_argument("--primary-language-only", action="store_true", help="Only check manifests for the repo's primary language")
    parser.add_argument("--ignore-tools", action="store_true", help="Ignore dev-dependencies and build tools")

    parser.add_argument("--reset", action="store_true", help="Ignore previous state and start fresh")
    parser.add_argument("--verbose", action="store_true", help="Enable verbose debug logging")
    
    args = parser.parse_args()

    # Configure logging
    log_level = logging.INFO if args.verbose else logging.WARNING
    
    if not os.path.exists("output"):
        os.makedirs("output")
        
    log_file = os.path.join("output", "crawler.log")
    
    logging.basicConfig(
        level=log_level,
        format='%(asctime)s - %(levelname)s - %(name)s - %(message)s',
        handlers=[
            logging.FileHandler(log_file),
            logging.StreamHandler()
        ]
    )
    
    if not args.verbose:
        logging.getLogger("github").setLevel(logging.WARNING)
        logging.getLogger("urllib3").setLevel(logging.WARNING)
    
    # Handle reset
    state_file = os.path.join("output", "crawler_state.pkl")
    if args.reset:
        if os.path.exists("output"):
            for filename in os.listdir("output"):
                file_path = os.path.join("output", filename)
                try:
                    if os.path.isfile(file_path) or os.path.islink(file_path):
                        if filename == "crawler.log":
                            with open(file_path, 'w'): pass
                            print("Log file cleared.")
                        else:
                            os.unlink(file_path)
                            print(f"Deleted {filename}")
                    elif os.path.isdir(file_path):
                        shutil.rmtree(file_path)
                        print(f"Deleted directory {filename}")
                except Exception as e:
                    print(f"Failed to delete {filename}: {e}")
        print("Output directory reset.")
    
    seeds = []
    if args.seeds:
        seeds.extend(args.seeds)
    if args.seeds_file:
        try:
            if args.seeds_file.endswith('.json'):
                with open(args.seeds_file, 'r') as f:
                    data = json.load(f)
                    if isinstance(data, list):
                        for item in data:
                            if isinstance(item, dict) and 'name' in item:
                                seeds.append(item['name'])
                            elif isinstance(item, str):
                                seeds.append(item)
            else:
                with open(args.seeds_file, 'r') as f:
                    file_seeds = [line.strip() for line in f if line.strip() and not line.startswith('#')]
                    seeds.extend(file_seeds)
        except Exception as e:
            print(f"Error reading seeds file: {e}")
            return

    if not seeds:
        print("Error: No seeds provided. Use --seeds or --seeds-file.")
        return
    
    token = args.token or os.environ.get("GITHUB_TOKEN")
    if not token:
        print("Warning: No GitHub token provided. Rate limits will be strict.")
    
    seeds = [s.strip().replace("https://github.com/", "").replace(".git", "") for s in seeds]
    
    # Initialize Gephi Streamer
    streamer = None
    if args.stream_to_gephi:
        print(f"Initializing Gephi Streamer (Workspace: {args.gephi_workspace})...")
        streamer = GephiStreamer(workspace=args.gephi_workspace)

    crawler = DependencyCrawler(token, 
                              primary_language_only=args.primary_language_only, 
                              ignore_tools=args.ignore_tools,
                              streamer=streamer)
    
    if streamer:
        # Initial sync of existing graph
        print(f"Syncing {crawler.graph.number_of_nodes()} nodes and {crawler.graph.number_of_edges()} edges to Gephi...")
        # Clear first? Maybe optional.
        # streamer.clear() 
        
        for node, data in crawler.graph.nodes(data=True):
            streamer.add_node(node, **data)
            
        for u, v, data in crawler.graph.edges(data=True):
            streamer.add_edge(u, v, **data)
            
        print("Initial sync complete.")

    # Callback for live updates
    def update_callback(graph):
        # This is called periodically by the crawler
        # But for streaming, we want granular updates.
        # Ideally, we hook into the crawler's add_node/add_edge methods.
        # Since we can't easily modify the crawler instance methods without subclassing or monkeypatching,
        # we will rely on a polling loop or just let the crawler run and periodic sync?
        # A better approach is to pass the streamer to the crawler if we modify crawler.py
        # OR, we can just poll for changes here if we run crawler in a thread.
        pass

    # Start Crawler in a thread
    print(f"Starting crawler with {len(seeds)} seeds...")
    crawl_thread = threading.Thread(target=crawler.crawl, args=(seeds, args.depth))
    crawl_thread.daemon = True
    crawl_thread.start()

    # Main loop for status and streaming
    try:
        last_node_count = 0
        last_edge_count = 0
        
        while crawl_thread.is_alive() or len(crawler.queue) > 0:
            if not args.verbose:
                print_status(crawler, args.depth)
            
            # Streaming Logic (Polling for changes)
            if streamer:
                # This is inefficient for large graphs (iterating all nodes).
                # Better: Modify crawler.py to accept an observer/callback for new items.
                # For now, let's do a diff check or just rely on the fact that we need to modify crawler.py for true streaming.
                # But wait, I can modify crawler.py! I should have done that.
                # Let's do that in the next step.
                pass

            time.sleep(0.5)
            
        print() # Newline after done
    except KeyboardInterrupt:
        print("\nCrawl interrupted by user. Exiting gracefully...")
        crawler.stop()
        return

    # Only run analysis if the crawl finished (queue is empty)
    if crawler.graph.number_of_nodes() > 0:
        print(f"Crawl complete. Running analysis...")
        analyzer = Analyzer(crawler.graph)
        analyzer.calculate_metrics()
        analyzer.export_results()
    else:
        print("Crawl interrupted or incomplete. Skipping analysis.")

if __name__ == "__main__":
    main()
