import networkx as nx
import json
from datetime import datetime
from dateutil.parser import parse as parse_date

import numpy as np
from scipy import stats
import itertools

def cliffs_delta(d1, d2):
    """
    Calculates Cliff's Delta effect size.
    d1, d2: lists of values
    Returns: delta value between -1 and 1
    """
    n1, n2 = len(d1), len(d2)
    if n1 == 0 or n2 == 0:
        return 0.0
        
    # Optimized calculation using numpy
    # Matrix of comparisons
    # 1 if d1[i] > d2[j], -1 if d1[i] < d2[j], 0 otherwise
    # We can do this with broadcasting
    
    # Convert to numpy arrays if not already
    d1 = np.array(d1)
    d2 = np.array(d2)
    
    # Expand dims to broadcast
    # (n1, 1) vs (1, n2) -> (n1, n2)
    mat = np.sign(d1[:, None] - d2[None, :])
    
    return np.sum(mat) / (n1 * n2)

class Analyzer:
    def __init__(self, graph):
        self.graph = graph
        self.results = {}
        
    def calculate_metrics(self):
        print("Calculating metrics...")
        
        # Filter graph for topological analysis
        # "Repositories written primarily in other languages are excluded from the topological analysis"
        SUPPORTED_LANGUAGES = {'Python', 'JavaScript', 'TypeScript', 'Rust'}
        
        # Create a view of the graph that only includes supported nodes
        # Nodes are supported if:
        # 1. They are packages (type='package') - we assume these are part of the ecosystem
        # 2. They are repos (type='repo') AND their primary language is supported
        
        nodes_to_keep = []
        for node, data in self.graph.nodes(data=True):
            if data.get('type') == 'package':
                nodes_to_keep.append(node)
            elif data.get('type') == 'repo':
                langs = data.get('languages', {})
                if not langs:
                    # If no languages found, we might keep it or drop it. 
                    # Methodology says "Repositories that lack a manifest file... are treated as Terminal Nodes".
                    # But here we are talking about "Repositories written primarily in other languages".
                    # If we don't know the language, we can't exclude it based on language.
                    # Let's keep it for now, or maybe it's safe to drop if it has no impact.
                    nodes_to_keep.append(node)
                else:
                    primary = max(langs.items(), key=lambda x: x[1])[0]
                    if primary in SUPPORTED_LANGUAGES:
                        nodes_to_keep.append(node)
        
        analysis_graph = self.graph.subgraph(nodes_to_keep)
        print(f"Topological Analysis Graph: {len(analysis_graph)} nodes (filtered from {len(self.graph)})")

        # Betweenness Centrality
        centrality = nx.betweenness_centrality(analysis_graph)
        nx.set_node_attributes(self.graph, centrality, "betweenness_centrality")
        
        # Maintenance Latency
        now = datetime.now(datetime.now().astimezone().tzinfo)
        for node, data in self.graph.nodes(data=True):
            if "last_commit" in data:
                try:
                    last_commit_date = parse_date(data["last_commit"])
                    latency = (now - last_commit_date).days
                    self.graph.nodes[node]["maintenance_latency_days"] = latency
                except Exception as e:
                    print(f"Error calculating latency for {node}: {e}")

        # Keystone Nodes (Top 5 by centrality)
        sorted_nodes = sorted(centrality.items(), key=lambda x: x[1], reverse=True)
        print("Top 5 Keystone Nodes:")
        keystones = []
        for node, score in sorted_nodes[:5]:
            print(f"{node}: {score}")
            self.graph.nodes[node]["is_keystone"] = True
            keystones.append({"node": node, "score": score})
        self.results["keystones"] = keystones

        # RQ1: Power Law Fit (Degree Distribution)
        self._analyze_topology()
        
        # RQ2: Depth vs Latency
        self._analyze_depth_latency()

    def _analyze_topology(self):
        degrees = [d for n, d in self.graph.degree()]
        if not degrees:
            return
            
        # Fit Power Law (Log-Log Regression)
        # log(P(k)) = -alpha * log(k) + c
        # We use the complementary cumulative distribution function (CCDF) for better stability
        # But for a simple check, we can just look at the degree sequence
        
        # Filter out 0 degrees for log
        degrees = [d for d in degrees if d > 0]
        if len(degrees) < 10:
            self.results["topology"] = {"error": "Not enough nodes"}
            return

        # Simple approach: Calculate alpha using Maximum Likelihood Estimation (MLE)
        # alpha = 1 + n / sum(ln(xi / xmin))
        data = np.array(degrees)
        xmin = min(data)
        n = len(data)
        alpha = 1 + n / np.sum(np.log(data / xmin))
        
        # Kolmogorov-Smirnov test to check goodness of fit (simplified)
        # We compare against a theoretical power law distribution
        D, p_value = stats.kstest(data, "powerlaw", args=(alpha, xmin))
        
        self.results["topology"] = {
            "alpha": float(alpha),
            "xmin": int(xmin),
            "ks_stat": float(D),
            "p_value": float(p_value),
            "is_scale_free": bool(p_value > 0.05) # Null hypothesis: data is drawn from power law
        }
        print(f"Topology Analysis: Alpha={alpha:.2f}, Scale-Free? {p_value > 0.05}")

    def _analyze_depth_latency(self):
        depth_groups = {}
        for node, data in self.graph.nodes(data=True):
            depth = data.get("depth", 0)
            latency = data.get("maintenance_latency_days")
            if latency is not None:
                if depth not in depth_groups:
                    depth_groups[depth] = []
                depth_groups[depth].append(latency)
        
        # Calculate stats per depth
        depth_stats = {}
        latencies_by_depth = []
        depth_labels = []
        
        sorted_depths = sorted(depth_groups.keys())
        for d in sorted_depths:
            lats = depth_groups[d]
            depth_stats[d] = {
                "count": len(lats),
                "median": float(np.median(lats)),
                "mean": float(np.mean(lats)),
                "std": float(np.std(lats))
            }
            latencies_by_depth.append(lats)
            depth_labels.append(d)
            
        # Kruskal-Wallis Test
        # H0: All groups have the same median latency
        kw_result = {}
        if len(latencies_by_depth) > 1:
            h_stat, p_value = stats.kruskal(*latencies_by_depth)
            kw_result = {
                "h_stat": float(h_stat),
                "p_value": float(p_value),
                "significant_divergence": bool(p_value < 0.05)
            }
            
            # Post-Hoc Analysis (Pairwise Mann-Whitney U with Bonferroni correction)
            # Used as a proxy for Dunn's test
            if p_value < 0.05:
                pairwise_results = []
                num_comparisons = len(latencies_by_depth) * (len(latencies_by_depth) - 1) / 2
                
                for i in range(len(latencies_by_depth)):
                    for j in range(i + 1, len(latencies_by_depth)):
                        d1_idx = depth_labels[i]
                        d2_idx = depth_labels[j]
                        l1 = latencies_by_depth[i]
                        l2 = latencies_by_depth[j]
                        
                        # Mann-Whitney U
                        u_stat, u_p = stats.mannwhitneyu(l1, l2, alternative='two-sided')
                        
                        # Cliff's Delta
                        delta = cliffs_delta(l1, l2)
                        
                        # Bonferroni Correction
                        adj_p = min(1.0, u_p * num_comparisons)
                        
                        pairwise_results.append({
                            "group1": d1_idx,
                            "group2": d2_idx,
                            "p_value": float(u_p),
                            "adj_p_value": float(adj_p),
                            "significant": bool(adj_p < 0.05),
                            "cliffs_delta": float(delta)
                        })
                kw_result["pairwise_comparisons"] = pairwise_results
        else:
            kw_result = {"error": "Not enough depth levels"}
            
        self.results["depth_latency"] = {
            "stats": depth_stats,
            "kruskal_wallis": kw_result
        }
        print(f"Depth Analysis: Significant Divergence? {kw_result.get('significant_divergence')}")

    def export_results(self, filename="results.json"):
        import os
        output_dir = "output"
        if not os.path.exists(output_dir):
            os.makedirs(output_dir)
            
        filepath = os.path.join(output_dir, filename)
        data = nx.node_link_data(self.graph)
        with open(filepath, "w") as f:
            json.dump(data, f, indent=2)
        print(f"Graph exported to {filepath}")
        
        # Export Research Report
        report_file = os.path.join(output_dir, "research_report.json")
        with open(report_file, "w") as f:
            json.dump(self.results, f, indent=2)
        print(f"Research Report exported to {report_file}")

