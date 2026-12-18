"""Client byte limits, shared by acquisition and native input validation."""

from .source_io import MIB

MAX_RESOURCE = 64 * MIB
MAX_INDEX_READ = 64 * MIB
MAX_SELECTED_RAW = 128 * MIB
MAX_NETWORK = 128 * MIB
MAX_CACHE_BYTES = 128 * MIB
MAX_ARCHIVE_BYTES = 128 * MIB

MAX_RANGE = 4 * MIB
MAX_BUNDLE_RAW = 512 * MIB
MAX_BUNDLE_COMPRESSED = 256 * MIB
MAX_CHUNKS = 4096
MAX_CHUNK_RAW = MIB
MAX_CHUNK_COMPRESSED = 2 * MIB
MAX_RECORDS = 4096

# Decoded JSON and legacy transfer bounds are independent of raw client sizes.
MAX_CRAFTING_TABLE_JSON_BYTES = 64 * MIB
MAX_CRAFTING_TOTAL_JSON_BYTES = 96 * MIB
MAX_DECODED_TABLE_PAIR_BYTES = 128 * MIB
MAX_TRANSFER_COMPRESSED_BYTES = 32 * MIB
MAX_TRANSFER_DECODED_BYTES = 256 * MIB
MAX_TARGET_TABLE_JSON_BYTES = 128 * MIB
MAX_PARENT_FACTS_BYTES = 1024 * MIB

# Limits for the multi-export facts archive and its metadata.
# The 1.0 English and Traditional Chinese name tables bring the full extraction to ~132 MiB.
MAX_FACTS_SELECTED_RAW = 144 * MIB
MAX_FACTS_ZIP_BYTES = 256 * MIB
MAX_FACTS_MEMBER_BYTES = 256 * MIB
MAX_FACTS_EXPANDED_BYTES = 1024 * MIB
MAX_FACTS_METADATA_BYTES = 4 * MIB
MAX_FACTS_TABLES_BYTES = 64 * MIB
MAX_TREE_REFERENCE_BYTES = 32 * MIB

# Limits for official PoE2 trade API snapshots (items/stats).
MAX_TRADE_BODY_BYTES = 16 * MIB
MAX_TRADE_RECEIPT_BYTES = MIB

# Limits for derived visual atlas extraction (DDS -> WebP sprite packing).
MAX_ART_SELECTED_RAW = 1024 * MIB
MAX_ART_CACHE_BYTES = 1024 * MIB
MAX_ART_RECORDS = 32768
MAX_ART_NETWORK = 1024 * MIB


def utilisation(resource_sizes, *, network_reserved=None):
    """Percentages for existing command summaries; leave receipts unchanged."""
    sizes = list(resource_sizes)
    result = {
        "largest_resource_percent": round(100 * max(sizes, default=0) / MAX_RESOURCE, 2),
        "selected_raw_percent": round(100 * sum(sizes) / MAX_SELECTED_RAW, 2),
    }
    if network_reserved is not None:
        result["network_reserved_percent"] = round(100 * network_reserved / MAX_NETWORK, 2)
    return result
