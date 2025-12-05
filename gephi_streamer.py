import requests
import json
import logging
import time

logger = logging.getLogger(__name__)

class GephiStreamer:
    def __init__(self, workspace="workspace1", host="localhost", port=8080):
        self.base_url = f"http://{host}:{port}/{workspace}"
        self.session = requests.Session()
        self.enabled = True
        
        # Test connection
        try:
            # Gephi Master doesn't always respond to root, but we can try a simple GET
            # Usually we just POST to update?dn=...
            pass
        except Exception as e:
            logger.warning(f"Gephi streaming might not be active: {e}")

    def _send(self, data):
        if not self.enabled:
            return
            
        url = f"{self.base_url}?operation=updateGraph"
        try:
            # Gephi expects a JSON stream, usually one JSON object per line or just the object
            # The standard format is: {"an": {"node_id": {"label": "Node Label", ...}}}
            # 'an' = add node, 'ae' = add edge, 'cn' = change node, 'ce' = change edge
            
            resp = self.session.post(url, data=json.dumps(data))
            if resp.status_code != 200:
                logger.warning(f"Gephi stream error: {resp.status_code} - {resp.text}")
        except Exception as e:
            logger.warning(f"Failed to stream to Gephi: {e}")
            # Don't disable, might be temporary
            
    def add_node(self, node_id, **attributes):
        """
        Adds or updates a node in Gephi.
        """
        # Format: {"an": {"node_id": {"label": "...", "size": 10, "r": 0, "g": 1, "b": 0}}}
        
        # Ensure attributes are JSON serializable
        clean_attrs = {}
        for k, v in attributes.items():
            if isinstance(v, (str, int, float, bool)):
                clean_attrs[k] = v
            elif isinstance(v, set):
                clean_attrs[k] = list(v)
            else:
                clean_attrs[k] = str(v)
                
        # Set label if not present
        if 'label' not in clean_attrs:
            clean_attrs['label'] = node_id
            
        data = {
            "an": {
                node_id: clean_attrs
            }
        }
        self._send(data)

    def add_edge(self, source, target, directed=True, **attributes):
        """
        Adds an edge in Gephi.
        """
        # Format: {"ae": {"edge_id": {"source": "A", "target": "B", "directed": true, ...}}}
        edge_id = f"{source}->{target}"
        
        clean_attrs = {}
        for k, v in attributes.items():
            if isinstance(v, (str, int, float, bool)):
                clean_attrs[k] = v
            else:
                clean_attrs[k] = str(v)
                
        clean_attrs['source'] = source
        clean_attrs['target'] = target
        clean_attrs['directed'] = directed
        
        data = {
            "ae": {
                edge_id: clean_attrs
            }
        }
        self._send(data)
        
    def clear(self):
        """
        Clears the graph in Gephi.
        """
        # DNA (Delete All)
        data = {"dn": {"filter": "ALL"}}
        self._send(data)
