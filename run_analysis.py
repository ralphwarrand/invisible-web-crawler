import pickle
import networkx as nx
from analyzer import Analyzer
import os

CACHE_FILE = os.path.join("output", "crawler_state.pkl")

def main():
    if not os.path.exists(CACHE_FILE):
        print(f"Error: {CACHE_FILE} not found. Run the crawler first.")
        return

    print(f"Loading state from {CACHE_FILE}...")
    with open(CACHE_FILE, "rb") as f:
        state = pickle.load(f)
        graph = state["graph"]
    
    print(f"Graph loaded: {graph.number_of_nodes()} nodes, {graph.number_of_edges()} edges.")
    
    analyzer = Analyzer(graph)
    analyzer.calculate_metrics()
    analyzer.export_results()

if __name__ == "__main__":
    main()
