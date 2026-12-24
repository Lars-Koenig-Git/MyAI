import json
import logging
import os
import time
import uuid
import re
import threading
from copy import deepcopy
from typing import List, Dict

logger = logging.getLogger(__name__)

_path_locks_guard = threading.Lock()
_path_locks = {}
_suspended_writes = set()
# M2 „Rückgängig“ after „Vergessen“: per memory file, what was just forgotten, only in this process.
_forgotten = {}


def tokenize(text: str) -> List[str]:
    """Simple tokenizer that splits on whitespace and removes punctuation."""
    return [word.strip('.,!?";') for word in text.split()]


def get_text_similarity(text1: str, text2: str) -> float:
    """Calculate Jaccard similarity between two texts."""
    if not text1 or not text2:
        return 0.0

    tokens1 = set(tokenize(text1.lower()))
    tokens2 = set(tokenize(text2.lower()))

    if not tokens1 and not tokens2:
        return 1.0
    if not tokens1 or not tokens2:
        return 0.0

    intersection = tokens1.intersection(tokens2)
    union = tokens1.union(tokens2)

    return len(intersection) / len(union)


class MemoryManager:
    @staticmethod
    def without_entry(entries, target):
        """Remove one selected entry and mark its surviving reciprocal links."""
        ident = target.get('id')
        unique = sum(row.get('id') == ident for row in entries if isinstance(row, dict)) == 1
        result = []
        for row in entries:
            if row is target:
                continue
            copy = deepcopy(row)
            if (
                unique
                and isinstance(row, dict)
                and row.get('owner') == target.get('owner')
                and row.get('character', '') == target.get('character', '')
            ):
                if row.get('id') == target.get('replaces_id') and row.get('superseded_by') == ident:
                    copy['superseded_entry_deleted'] = True
                if row.get('id') == target.get('superseded_by') and row.get('replaces_id') == ident:
                    copy['replacement_origin_deleted'] = True
            result.append(copy)
        return result

    def __init__(self, data_dir: str):
        self.memory_file = os.path.join(data_dir, "memory.json")
        self._lock_key = os.path.normcase(os.path.abspath(self.memory_file))
        with _path_locks_guard:
            self.transaction = _path_locks.setdefault(self._lock_key, threading.RLock())
        self.ensure_file_exists()

    def suspend_writes(self):
        """Keep a committed device update recoverable until the next start."""
        with self.transaction:
            _suspended_writes.add(self._lock_key)

    def ensure_file_exists(self):
        """Create memory file if it doesn't exist."""
        with self.transaction:
            if not os.path.exists(self.memory_file):
                self.save([])

    def load_all(self) -> List[Dict]:
        """Load all memory entries from JSON file (unfiltered)."""
        from myai.base.atomic_io import read_json_bytes

        with self.transaction:
            if not os.path.exists(self.memory_file):
                return []
            try:
                data = json.loads(read_json_bytes(self.memory_file))
                if isinstance(data, list):
                    return self._validate_entries(data)
            except (json.JSONDecodeError, PermissionError) as e:
                logger.error("Error loading memory.json: %s", e)
                return self._migrate_from_legacy()
            return []

    def load(self, owner: str = None) -> List[Dict]:
        """Load memory entries, optionally filtered by owner."""
        entries = self.load_all()
        if owner is None:
            return entries
        return [e for e in entries if e.get("owner") == owner]

    def _validate_entries(self, entries: List[Dict]) -> List[Dict]:
        """Ensure all entries have required fields."""
        validated = []
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            if "id" not in entry:
                entry["id"] = str(uuid.uuid4())
            if "timestamp" not in entry:
                entry["timestamp"] = int(time.time())
            if "source" not in entry:
                entry["source"] = "unknown"
            if "category" not in entry:
                entry["category"] = "fact"
            if "uses" not in entry:
                entry["uses"] = 0
            validated.append(entry)
        return validated

    def _migrate_from_legacy(self) -> List[Dict]:
        """Migrate from old text format to JSON if needed."""
        legacy_path = os.path.join(os.path.dirname(self.memory_file), "memory.txt")
        if not os.path.exists(legacy_path):
            return []

        logger.info("Converting legacy memory.txt to new JSON format")
        try:
            with open(legacy_path, "r", encoding="utf-8") as f:
                lines = [ln.strip() for ln in f.readlines() if ln.strip()]

            entries = []
            for line in lines:
                entries.append(
                    {
                        "id": str(uuid.uuid4()),
                        "text": line,
                        "timestamp": int(time.time()),
                        "source": "user",
                        "category": "fact",
                    }
                )

            self.save(entries)
            return entries
        except Exception as e:
            logger.error("Failed to convert legacy memory: %s", e)
            return []

    def save(self, entries: List[Dict]):
        """Save memory entries to JSON file."""
        # Validate entries before saving
        for entry in entries:
            if "id" not in entry:
                entry["id"] = str(uuid.uuid4())
            if "timestamp" not in entry:
                entry["timestamp"] = int(time.time())
            if "source" not in entry:
                entry["source"] = "user"
            if "category" not in entry:
                entry["category"] = "fact"

        from myai.base.atomic_io import atomic_write_json

        with self.transaction:
            if self._lock_key in _suspended_writes:
                raise OSError("MyAI neu starten, um den Erinnerungsabgleich abzuschließen.")
            atomic_write_json(self.memory_file, entries, ensure_ascii=False, indent=2)

    # How long „Rückgängig“ can bring a forgotten memory back (the message shows for a few seconds),
    # and how many forgotten memories are held for it at most. Nothing of it is written anywhere.
    FORGOTTEN_SECONDS = 120
    FORGOTTEN_MAX = 200

    def forget(self, memory_id: str, owner: str = None) -> Dict:
        """Remove one memory of ``owner`` (``None``: auth is off) and keep it briefly for ``restore``.

        Raises KeyError if there is none, ValueError if the identifier names several.
        """
        with self.transaction:
            all_mem = self.load_all()
            # IDs can collide across owners; removing every row with that ID would remove somebody else's data.
            matches = [m for m in all_mem if m.get("id") == memory_id and (owner is None or m.get("owner") == owner)]
            if not matches:
                raise KeyError(memory_id)
            if len(matches) != 1:
                raise ValueError("Memory ID is ambiguous")
            target = matches[0]
            index = next(i for i, row in enumerate(all_mem) if row is target)
            result = self.without_entry(all_mem, target)
            self.save(result)
            now = time.monotonic()
            store = _forgotten.setdefault(self._lock_key, {})
            for key in [key for key, item in store.items() if now - item["at"] > self.FORGOTTEN_SECONDS]:
                del store[key]
            # The limit counts per account, so one account forgetting a lot takes nobody else's „Rückgängig“.
            while (own := [key for key in store if key[0] == owner]) and len(own) >= self.FORGOTTEN_MAX:
                del store[min(own, key=lambda key: store[key]["at"])]
            store[(owner, memory_id)] = {"at": now, "index": index, "entry": deepcopy(target)}
            return target

    @staticmethod
    def _relink(entries, restored):
        """Set the replacement-chain marks of ``restored`` and its two neighbours from what is there now.

        Several memories of one chain can be forgotten and brought back in any order (and a neighbour
        may be gone meanwhile), so the marks are derived from the current entries, not remembered.
        """
        owner = restored.get("owner")
        own = [row for row in entries if isinstance(row, dict) and row.get("owner") == owner]
        wanted = {restored.get("id"), restored.get("replaces_id"), restored.get("superseded_by")} - {None}
        for row in own:
            if row.get("id") not in wanted:
                continue
            for link, reciprocal, marker in (
                ("replaces_id", "superseded_by", "replacement_origin_deleted"),
                ("superseded_by", "replaces_id", "superseded_entry_deleted"),
            ):
                other = row.get(link)
                if other is None:
                    continue
                found = [item for item in own if item.get("id") == other]
                if not found:
                    row[marker] = True
                elif len(found) == 1 and found[0].get(reciprocal) == row.get("id"):
                    row.pop(marker, None)

    def restore(self, memory_id: str, owner: str = None) -> Dict:
        """„Rückgängig“: bring a memory just forgotten with ``forget`` back unchanged, at its old place.

        Raises KeyError if it is too late (or never was), ValueError if the identifier is in use again.
        """
        with self.transaction:
            store = _forgotten.get(self._lock_key, {})
            item = store.get((owner, memory_id))
            if not item or time.monotonic() - item["at"] > self.FORGOTTEN_SECONDS:
                store.pop((owner, memory_id), None)
                raise KeyError(memory_id)
            entry = item["entry"]
            all_mem = self.load_all()
            if any(row.get("id") == memory_id and row.get("owner") == entry.get("owner") for row in all_mem):
                raise ValueError("Memory exists again")
            restored = deepcopy(entry)
            all_mem.insert(min(item["index"], len(all_mem)), restored)
            self._relink(all_mem, restored)
            self.save(all_mem)
            del store[(owner, memory_id)]
            return entry

    def add_entry(self, text: str, source: str = "user", category: str = "fact", owner: str = None) -> Dict:
        """Add a new memory entry."""
        if not text.strip():
            raise ValueError("Memory text cannot be empty")

        entry = {
            "id": str(uuid.uuid4()),
            "text": text.strip(),
            "timestamp": int(time.time()),
            "source": source,
            "category": category,
            "uses": 0,
        }
        if owner:
            entry["owner"] = owner
        return entry

    def find_duplicates(self, text: str, entries: List[Dict] = None) -> List[Dict]:
        """Find duplicate memory entries based on text content."""
        if entries is None:
            entries = self.load()

        text_lower = text.strip().lower()
        return [entry for entry in entries if entry["text"].lower() == text_lower]

    def get_relevant_memories(self, query: str, memories: list, threshold: float = 0.05, max_items: int = 8):
        """Get memories that are relevant to the query based on text similarity and semantic keyword matching."""
        if not memories or not query.strip():
            return []

        # Define keyword categories for semantic matching
        identity_words = ["name", "who", "i", "am", "called", "identity", "myself", "me", "my"]
        contact_words = ["phone", "email", "address", "contact", "number", "where", "located", "reach"]
        preference_words = ["like", "prefer", "favorite", "want", "love", "hate", "dislike", "enjoy", "interested"]
        task_words = ["todo", "task", "remind", "meeting", "appointment", "schedule", "deadline"]
        fact_words = ["what", "when", "where", "how", "why", "explain", "describe", "information", "know"]

        query_lower = query.lower()

        # Determine query type based on keywords
        query_type = None
        if any(word in query_lower for word in identity_words):
            query_type = "identity"
        elif any(word in query_lower for word in contact_words):
            query_type = "contact"
        elif any(word in query_lower for word in preference_words):
            query_type = "preference"
        elif any(word in query_lower for word in task_words):
            query_type = "task"
        elif any(word in query_lower for word in fact_words):
            query_type = "fact"

        relevant = []
        identity_memories = []
        other_memories = []

        # Separate identity memories from others
        for memory in memories:
            memory_text = memory["text"].lower()
            # Check if this is an identity memory (contains name patterns or identity indicators)
            is_identity = any(
                [
                    re.search(r'\b[A-Z][a-z]+ [A-Z][a-z]+\b', memory["text"]),
                    any(
                        word in memory_text
                        for word in ["name is", "i'm", "i am", "called", "my name", "named", "call me"]
                    ),
                ]
            )
            if is_identity:
                identity_memories.append(memory)
            else:
                other_memories.append(memory)

        # For identity queries, include all identity memories regardless of similarity
        if query_type == "identity" and identity_memories:
            # Give them high scores to ensure they're included first
            for memory in identity_memories:
                relevant.append((0.9, memory))  # High score for identity memories in identity queries

        # Process other memories with similarity scoring
        for memory in other_memories:
            memory_text = memory["text"].lower()
            memory_tokens = set(tokenize(memory_text))
            query_tokens = set(tokenize(query_lower))

            # Calculate base Jaccard similarity
            if not query_tokens or not memory_tokens:
                continue

            base_similarity = len(query_tokens & memory_tokens) / len(query_tokens | memory_tokens)
            final_score = base_similarity

            # Apply boosts based on semantic matching
            if query_type == "contact":
                # Boost memories with contact information
                has_contact_info = any(
                    word in memory_text
                    for word in ["@gmail.com", "@", ".com", "phone", "number", "address", "http", "www", "tel:"]
                )
                if has_contact_info:
                    final_score *= 1.4  # 40% boost for contact-related memories

            elif query_type == "preference":
                # Boost memories with preference indicators
                has_preference = any(
                    word in memory_text
                    for word in ["like", "love", "hate", "dislike", "prefer", "favorite", "enjoy", "interested"]
                )
                if has_preference:
                    final_score *= 1.3  # 30% boost for preference-related memories

            elif query_type == "task":
                # Boost memories with task indicators
                has_task = any(
                    word in memory_text
                    for word in ["todo", "task", "remind", "meeting", "appointment", "schedule", "deadline", "need to"]
                )
                if has_task:
                    final_score *= 1.3  # 30% boost for task-related memories

            # Always consider exact phrase matches as highly relevant
            if query.lower() in memory["text"].lower():
                final_score = max(final_score, 0.8)  # Ensure high relevance for exact matches

            # Include memory if it meets threshold after boosts
            if final_score >= threshold:
                relevant.append((final_score, memory))

        # Sort by final score (descending) and return top matches
        relevant.sort(key=lambda x: x[0], reverse=True)
        return [mem for _, mem in relevant[:max_items]]
