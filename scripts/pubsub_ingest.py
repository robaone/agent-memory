import argparse
import datetime
import json
import os
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple, Union

import requests

# Ensure the local script directory is in the import search path
sys.path.insert(0, str(Path(__file__).resolve().parent))
import db_init
import record_event

# Attempt to import Google Cloud Pub/Sub library, fallback gracefully if not installed
try:
    from google.cloud import pubsub_v1
    PUBSUB_AVAILABLE = True
except ImportError:
    pubsub_v1 = None
    PUBSUB_AVAILABLE = False


class MockMessage:
    """
    A simulated Pub/Sub message matching the interface of the google-cloud-pubsub Message class.
    """
    def __init__(self, message_id: str, data: bytes, ack_id: str, attributes: Optional[Dict[str, str]] = None):
        self.message_id = message_id
        self.data = data
        self.attributes = attributes or {}
        self.ack_id = ack_id
        self.acked = False
        self.nacked = False

    def ack(self) -> None:
        self.acked = True

    def nack(self) -> None:
        self.nacked = True


class MockSubscriberClient:
    """
    A simulated Google Cloud Pub/Sub SubscriberClient for testing and offline/mock execution.
    """
    def __init__(self, messages: Optional[List[MockMessage]] = None):
        self.messages = messages or []

    def subscription_path(self, project_id: str, subscription_id: str) -> str:
        return f"projects/{project_id}/subscriptions/{subscription_id}"

    def pull(
        self,
        request: Optional[dict] = None,
        *,
        subscription: Optional[str] = None,
        max_messages: Optional[int] = None,
        timeout: Optional[float] = None,
        **kwargs,
    ) -> Any:
        if request is None:
            request = {}
        sub = request.get("subscription", subscription)
        limit = request.get("max_messages", max_messages or 10)

        pulled = []
        for msg in self.messages:
            if not msg.acked and not msg.nacked:
                pulled.append(msg)
                if len(pulled) >= limit:
                    break

        class MockReceivedMessage:
            def __init__(self, message: MockMessage):
                self.message = message
                self.ack_id = message.ack_id

        class MockPullResponse:
            def __init__(self, received_messages: List[MockReceivedMessage]):
                self.received_messages = received_messages

        return MockPullResponse([MockReceivedMessage(m) for m in pulled])

    def acknowledge(self, request: Optional[dict] = None, *, subscription: Optional[str] = None, ack_ids: Optional[List[str]] = None) -> None:
        if request is None:
            request = {}
        ids = request.get("ack_ids", ack_ids or [])
        for ack_id in ids:
            for msg in self.messages:
                if msg.ack_id == ack_id:
                    msg.ack()

    def modify_ack_deadline(self, request: Optional[dict] = None, *, subscription: Optional[str] = None, ack_ids: Optional[List[str]] = None, ack_deadline_seconds: Optional[int] = None) -> None:
        if request is None:
            request = {}
        ids = request.get("ack_ids", ack_ids or [])
        deadline = request.get("ack_deadline_seconds", ack_deadline_seconds)
        if deadline == 0:
            for ack_id in ids:
                for msg in self.messages:
                    if msg.ack_id == ack_id:
                        msg.nack()


def load_pubsub_config(config_path: Optional[Union[str, Path]] = None) -> dict:
    """
    Loads pubsub-specific settings from the main memory JSON configuration file.
    """
    try:
        config, resolved_path = db_init.load_config(config_path)
    except FileNotFoundError:
        # Fallback to sensible defaults if no config exists
        config = {}
        resolved_path = Path("defaults")

    pubsub_config = config.get("pubsub", {})
    if not isinstance(pubsub_config, dict):
        raise ValueError(f"Config key 'pubsub' in {resolved_path} must be a JSON object.")

    # Populate and validate settings
    settings = {
        "project_id": pubsub_config.get("project_id", "mock-project"),
        "subscription_id": pubsub_config.get("subscription_id", "mock-subscription"),
        "batch_size": pubsub_config.get("batch_size", 10),
        "batch_timeout_seconds": pubsub_config.get("batch_timeout_seconds", 5.0),
        "daemon_mode": pubsub_config.get("daemon_mode", False),
        "max_retries": pubsub_config.get("max_retries", 3),
        "retry_backoff_seconds": pubsub_config.get("retry_backoff_seconds", 1.0),
        "llm_enabled": pubsub_config.get("llm_enabled", True),
        "llm_url": pubsub_config.get("llm_url", "http://localhost:11434/api/generate"),
        "llm_model": pubsub_config.get("llm_model", "llama3.1:8b"),
    }

    if not isinstance(settings["batch_size"], int) or settings["batch_size"] <= 0:
        raise ValueError("pubsub.batch_size must be a positive integer.")
    if not isinstance(settings["batch_timeout_seconds"], (int, float)) or settings["batch_timeout_seconds"] <= 0:
        raise ValueError("pubsub.batch_timeout_seconds must be a positive number.")
    if not isinstance(settings["daemon_mode"], bool):
        raise ValueError("pubsub.daemon_mode must be a boolean.")
    if not isinstance(settings["max_retries"], int) or settings["max_retries"] < 0:
        raise ValueError("pubsub.max_retries must be a non-negative integer.")
    if not isinstance(settings["retry_backoff_seconds"], (int, float)) or settings["retry_backoff_seconds"] <= 0:
        raise ValueError("pubsub.retry_backoff_seconds must be a positive number.")
    if not isinstance(settings["llm_enabled"], bool):
        raise ValueError("pubsub.llm_enabled must be a boolean.")
    if not isinstance(settings["llm_url"], str) or not settings["llm_url"].strip():
        raise ValueError("pubsub.llm_url must be a non-empty string.")
    if not isinstance(settings["llm_model"], str) or not settings["llm_model"].strip():
        raise ValueError("pubsub.llm_model must be a non-empty string.")

    return settings


def generate_mock_messages() -> List[MockMessage]:
    """
    Generates a list of mock external events, including both structured messages
    and raw unstructured messages (which test the local LLM path).
    """
    now_str = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%d %H:%M:%S")

    # 1. Structured messages (bypass LLM)
    structured_events = [
        {
            "type": "context_note",
            "tags": ["external", "email"],
            "payload": {
                "subject": "Scheduled Maintenance Notification",
                "content": "Database maintenance is scheduled for Sunday at 02:00 UTC."
            },
            "source_id": "email-msg-902",
            "timestamp": now_str
        }
    ]

    # 2. Raw, unstructured messages (require LLM data structuring)
    unstructured_payloads = [
        "Hey! Just checking in to log that I spent $15.50 on lunch at Cafe Blue today for food category in USD.",
        "HEALTH UPDATE: my blood pressure was measured at 120 and heart rate was 75 bpm. Feeling excellent today!",
        "Ticket update: PROJ-101 'Deploy authentication service update' is now Completed"
    ]

    messages = []

    # Add structured messages
    for i, event in enumerate(structured_events):
        messages.append(
            MockMessage(
                message_id=f"msg-structured-{100 + i}",
                data=json.dumps(event).encode("utf-8"),
                ack_id=f"ack-structured-{100 + i}"
            )
        )

    # Add unstructured messages
    for i, raw_text in enumerate(unstructured_payloads):
        messages.append(
            MockMessage(
                message_id=f"msg-unstructured-{200 + i}",
                data=raw_text.encode("utf-8"),
                ack_id=f"ack-unstructured-{200 + i}"
            )
        )

    return messages


def extract_first_json_object(text: str) -> Optional[str]:
    """
    Scans text from the first open brace '{' and finds the exact matching closing brace '}',
    ignoring any braces found inside string literals or escaped characters.
    """
    first_brace = text.find("{")
    if first_brace == -1:
        return None

    brace_count = 0
    in_string = False
    escape = False

    for i in range(first_brace, len(text)):
        char = text[i]

        if char == '"' and not escape:
            in_string = not in_string

        if char == '\\' and in_string:
            escape = not escape
        else:
            escape = False

        if not in_string:
            if char == '{':
                brace_count += 1
            elif char == '}':
                brace_count -= 1
                if brace_count == 0:
                    return text[first_brace:i + 1]
    return None


def structure_message_with_llm(
    message_text: str,
    model_name: str,
    api_url: str,
) -> Optional[dict]:
    """
    Calls a local Ollama LLM to classify and structure raw unstructured text
    into a JSON envelope matching one of the schemas defined in schemas.json.
    """
    try:
        schemas = record_event.load_schemas()
        payload_schemas = schemas.get("payload_schemas", {})
    except Exception as e:
        print(f"Error loading schemas for LLM classification: {e}", file=sys.stderr)
        return None

    # Summarize available schemas for the LLM prompt
    schemas_summary = []
    for schema_type, schema_val in payload_schemas.items():
        props = schema_val.get("properties", {})
        required = schema_val.get("required", [])

        props_desc = []
        for prop_name, prop_val in props.items():
            req_tag = " (required)" if prop_name in required else ""
            props_desc.append(f"    - {prop_name}: {prop_val.get('type')}{req_tag}")

        schemas_summary.append(
            f"- Schema Type: '{schema_type}'\n"
            f"  Required Fields: {', '.join(required)}\n"
            f"  Properties:\n" + "\n".join(props_desc)
        )

    schemas_text = "\n\n".join(schemas_summary)

    system_prompt = (
        "You are an expert data-extraction agent. "
        "Your task is to take an unstructured or non-conforming text/JSON input and convert it into a structured JSON envelope matching ONE of the schemas listed below.\n\n"
        "### Available Schemas:\n"
        f"{schemas_text}\n\n"
        "### Schema Selection Guidelines:\n"
        "1. TICKET/TASK UPDATES: If the input contains a ticket/task ID (such as 'PROJ-101' or similar) and describes status, updates, or completions, you MUST choose the 'ticket_status' schema. Extracted payload properties: 'ticket_id' and 'status'.\n"
        "2. JOURNAL ENTRIES: If you choose the 'journal' schema, you MUST include a 'sentiment' property ('positive', 'negative', or 'neutral') and a 'content' property.\n"
        "3. CONTEXT NOTES: Use 'context_note' as a generic fallback only if the input does not match any other schema.\n\n"
        "### Output Requirements:\n"
        "1. Extract information to populate properties exactly matching the chosen schema properties.\n"
        "2. If there is a key reference (like a ticket key e.g. PROJ-101, or record id), use it as 'source_id'.\n"
        "3. Output ONLY the raw JSON object. Do NOT wrap it in ```json blocks or add any markdown/preamble/explanation."
    )

    json_format_template = (
        "{\n"
        '  "type": "<chosen_schema_type>",\n'
        '  "tags": ["external", "extracted", ...],\n'
        '  "payload": {\n'
        "    ...properties matching chosen_schema_type...\n"
        "  },\n"
        '  "source_id": "<derived_source_id_or_null>",\n'
        '  "timestamp": "<timestamp_or_null>"\n'
        "}"
    )

    full_prompt = (
        f"{system_prompt}\n\n"
        f"Format output exactly like this template:\n{json_format_template}\n\n"
        f"Unstructured/Non-conforming Input:\n\"{message_text}\"\n\n"
        f"Extracted JSON:"
    )

    try:
        response = requests.post(
            api_url,
            json={
                "model": model_name,
                "prompt": full_prompt,
                "stream": False,
                "options": {
                    "temperature": 0.0  # Force strict determinism
                }
            },
            timeout=60.0
        )
        response.raise_for_status()
        raw_output = response.json().get("response", "").strip()

        # Resilient curly-brace scanning to extract only the JSON block using matching logic
        json_str = extract_first_json_object(raw_output)
        if json_str:
            return json.loads(json_str)

        # Fallback to direct parse if braces not found
        return json.loads(raw_output)
    except Exception as e:
        print(f"LLM data structuring failed: {e}", file=sys.stderr)
        if 'raw_output' in locals():
            print(f"--- RAW MODEL OUTPUT ---\n{raw_output}\n------------------------", file=sys.stderr)
        return None


def ingest_single_payload(
    data_str: str,
    config_path: Optional[Union[str, Path]] = None,
    dry_run: bool = True,
    llm_enabled: bool = True,
    llm_model: str = "llama3.1:8b",
    llm_url: str = "http://localhost:11434/api/generate",
) -> int:
    """
    Processes a single raw or structured payload string, validates it, and writes it to the database.
    Returns the event ID on success, or raises ValueError/RuntimeError on failure.
    """
    # Inspect if the payload is already structured JSON
    data = None
    is_structured = False
    try:
        data = json.loads(data_str)
        if isinstance(data, dict) and "type" in data and "payload" in data:
            is_structured = True
    except Exception:
        pass  # It's either raw unstructured text or unstructured JSON

    # Check if the structured message conforms to the schemas
    is_valid_schema = False
    schema_err = None
    if is_structured:
        try:
            event_type = data.get("type")
            tags = data.get("tags", [])
            payload = data.get("payload")

            # Basic structure validation
            if (
                isinstance(event_type, str) and event_type.strip()
                and isinstance(tags, list) and all(isinstance(t, str) for t in tags)
                and isinstance(payload, dict)
            ):
                # Schema properties/required keys validation
                record_event.validate_standard_payload(event_type, payload)
                is_valid_schema = True
        except Exception as err:
            # Catch schema violations or missing keys to trigger LLM fallback
            is_valid_schema = False
            schema_err = err

    # Fallback to local LLM if message is unstructured OR structured but non-conforming
    if not is_valid_schema and llm_enabled:
        if is_structured:
            print("Message data is structured but does not match schema definitions. Passing to local LLM for conversion...")
            # Format as pretty JSON string to help the LLM understand it better
            llm_input_text = json.dumps(data, indent=2)
        else:
            print(f"Message data is unstructured. Passing to local LLM ({llm_model})...")
            llm_input_text = data_str

        structured_data = structure_message_with_llm(
            message_text=llm_input_text,
            model_name=llm_model,
            api_url=llm_url
        )
        if structured_data and isinstance(structured_data, dict):
            event_type = structured_data.get("type")
            tags = structured_data.get("tags", [])
            payload = structured_data.get("payload")

            if (
                isinstance(event_type, str)
                and event_type.strip()
                and isinstance(tags, list)
                and all(isinstance(t, str) and t.strip() for t in tags)
                and isinstance(payload, dict)
            ):
                record_event.validate_standard_payload(event_type, payload)
                data = structured_data
                is_valid_schema = True
                print("Successfully structured/converted message using local LLM.")
            else:
                raise ValueError("Local LLM returned JSON that does not match the required envelope/schema.")
        else:
            raise RuntimeError("Local LLM failed to convert the unstructured or non-conforming data.")

    # Fail fast if message remains unstructured/non-conforming
    if not is_valid_schema:
        if schema_err:
            raise ValueError(f"Message data does not conform to schemas and local LLM is disabled or failed to convert it. Schema error: {schema_err}")
        else:
            raise ValueError("Message data does not conform to schemas and local LLM is disabled or failed to convert it.")

    # Extract final fields
    event_type = data.get("type")
    tags = data.get("tags", [])
    payload = data.get("payload")
    source_id = data.get("source_id")
    timestamp = data.get("timestamp")
    fingerprint = data.get("fingerprint")

    # Database execution
    if dry_run:
        fp = fingerprint or record_event.generate_fingerprint(
            event_type=event_type,
            tags=tags,
            payload=payload,
            source_id=source_id,
            timestamp=timestamp,
        )
        print(f"[DRY RUN] Would write event type '{event_type}' (source_id: {source_id}, fingerprint: {fp})")
        return 0
    else:
        event_id = record_event.record_event(
            event_type=event_type,
            tags=tags,
            payload=payload,
            config_path=config_path,
            source_id=source_id,
            fingerprint=fingerprint,
            timestamp=timestamp,
        )
        return event_id


def process_batch(
    client: Any,
    subscription_path: str,
    received_messages: List[Any],
    config_path: Optional[Union[str, Path]] = None,
    dry_run: bool = True,
    max_retries: int = 3,
    backoff_factor: float = 1.0,
    llm_enabled: bool = True,
    llm_model: str = "llama3.1:8b",
    llm_url: str = "http://localhost:11434/api/generate",
) -> Tuple[int, int]:
    """
    Processes a list of pulled Pub/Sub messages, structures unstructured data using
    the local LLM if enabled, validates schemas, writes records to the SQLite database,
    and executes fine-grained acknowledgment (ack/nack).
    """
    if not received_messages:
        return 0, 0

    to_ack = []
    to_nack = []
    success_count = 0
    poison_pill_count = 0

    for r_msg in received_messages:
        msg = r_msg.message
        ack_id = r_msg.ack_id
        msg_id = msg.message_id

        try:
            # 1. Decode bytes payload to string
            try:
                data_str = msg.data.decode("utf-8")
            except Exception as decode_err:
                raise ValueError(f"Payload is not valid UTF-8 string data: {decode_err}")

            # 2. Inspect if the payload is already structured JSON
            data = None
            is_structured = False
            try:
                data = json.loads(data_str)
                if isinstance(data, dict) and "type" in data and "payload" in data:
                    is_structured = True
            except Exception:
                pass  # It's either raw unstructured text or unstructured JSON

            # 3. Check if the structured message conforms to the schemas
            is_valid_schema = False
            schema_err = None
            if is_structured:
                try:
                    event_type = data.get("type")
                    tags = data.get("tags", [])
                    payload = data.get("payload")

                    # Basic structure validation
                    if (
                        isinstance(event_type, str) and event_type.strip()
                        and isinstance(tags, list) and all(isinstance(t, str) for t in tags)
                        and isinstance(payload, dict)
                    ):
                        # Schema properties/required keys validation
                        record_event.validate_standard_payload(event_type, payload)
                        is_valid_schema = True
                except Exception as err:
                    # Catch schema violations or missing keys to trigger LLM fallback
                    is_valid_schema = False
                    schema_err = err

            # 4. Fallback to local LLM if message is unstructured OR structured but non-conforming
            if not is_valid_schema and llm_enabled:
                if is_structured:
                    print(f"Message {msg_id} is structured but does not match schema definitions. Passing to local LLM for conversion...")
                    # Format as pretty JSON string to help the LLM understand it better
                    llm_input_text = json.dumps(data, indent=2)
                else:
                    print(f"Message {msg_id} is unstructured. Passing to local LLM ({llm_model})...")
                    llm_input_text = data_str

                structured_data = structure_message_with_llm(
                    message_text=llm_input_text,
                    model_name=llm_model,
                    api_url=llm_url
                )
                if structured_data and isinstance(structured_data, dict):
                    event_type = structured_data.get("type")
                    tags = structured_data.get("tags", [])
                    payload = structured_data.get("payload")

                    if (
                        isinstance(event_type, str)
                        and event_type.strip()
                        and isinstance(tags, list)
                        and all(isinstance(t, str) and t.strip() for t in tags)
                        and isinstance(payload, dict)
                    ):
                        record_event.validate_standard_payload(event_type, payload)
                        data = structured_data
                        is_valid_schema = True
                        print(f"Successfully structured/converted message {msg_id} using local LLM.")
                    else:
                        raise ValueError("Local LLM returned JSON that does not match the required envelope/schema.")
                else:
                    raise RuntimeError("Local LLM failed to convert the unstructured or non-conforming data.")

            # 5. Fail fast if message remains unstructured/non-conforming
            if not is_valid_schema:
                if schema_err:
                    raise ValueError(f"Message data does not conform to schemas and local LLM is disabled or failed to convert it. Schema error: {schema_err}")
                else:
                    raise ValueError("Message data does not conform to schemas and local LLM is disabled or failed to convert it.")

            # Extract final fields
            event_type = data.get("type")
            tags = data.get("tags", [])
            payload = data.get("payload")
            source_id = data.get("source_id")
            timestamp = data.get("timestamp")
            fingerprint = data.get("fingerprint")

            # 6. Database execution with transient lock retry handling
            attempt = 0
            while True:
                try:
                    if dry_run:
                        fp = fingerprint or record_event.generate_fingerprint(
                            event_type=event_type,
                            tags=tags,
                            payload=payload,
                            source_id=source_id,
                            timestamp=timestamp,
                        )
                        print(f"[DRY RUN] Would write event type '{event_type}' (source_id: {source_id}, fingerprint: {fp})")
                    else:
                        event_id = record_event.record_event(
                            event_type=event_type,
                            tags=tags,
                            payload=payload,
                            config_path=config_path,
                            source_id=source_id,
                            fingerprint=fingerprint,
                            timestamp=timestamp,
                        )
                        print(f"Successfully recorded event {event_id} of type '{event_type}' (source_id: {source_id})")

                    # Log message for ack queue
                    to_ack.append(ack_id)
                    success_count += 1
                    break

                except ValueError as db_err:
                    # Treat DB/config-level ValueErrors as operational failures (do not discard the message)
                    raise RuntimeError(str(db_err)) from db_err
                except Exception as db_err:
                    # Catch transient database locking errors
                    err_str = str(db_err).lower()
                    is_transient = "locked" in err_str or "busy" in err_str
                    if is_transient and attempt < max_retries:
                        attempt += 1
                        sleep_time = backoff_factor * (2 ** (attempt - 1))
                        print(f"Transient DB lock on message {msg_id}, retrying in {sleep_time:.2f}s (Attempt {attempt}/{max_retries})...", file=sys.stderr)
                        time.sleep(sleep_time)
                    else:
                        # Non-transient error or retries exhausted: throw exception up to be nacked
                        raise

        except ValueError as val_err:
            # Poison Pills: structural or schema validation failures should be acked to prevent head-of-line blocking
            # but only if safely written to the DLQ first to prevent data loss.
            print(f"Poison Pill: Validation failed for message {msg_id}: {val_err}.", file=sys.stderr)

            # Save the failed event to the dead-letter queue (DLQ)
            try:
                dlq_payload = msg.data.decode("utf-8", errors="replace")
            except Exception:
                dlq_payload = str(msg.data)

            if dry_run:
                print(f"[DRY RUN] Would record unprocessed event to DLQ. Reason: {val_err}")
                to_ack.append(ack_id)
                poison_pill_count += 1
            else:
                try:
                    record_event.record_unprocessed_event(
                        payload=dlq_payload,
                        failure_reason=str(val_err),
                        config_path=config_path,
                    )
                    to_ack.append(ack_id)
                    poison_pill_count += 1
                    print(f"Successfully recorded poison pill message {msg_id} to DLQ. Message will be acknowledged/discarded.", file=sys.stderr)
                except Exception as dlq_err:
                    print(f"Failed to write to dead-letter queue: {dlq_err}. Message will be nacked for retry.", file=sys.stderr)
                    to_nack.append(ack_id)

        except Exception as exc:
            # Operational / transient issues: nack the message so it triggers a retry via Pub/Sub redelivery
            print(f"Transient Processing Error for message {msg_id}: {exc}. Message will be nacked for retry.", file=sys.stderr)
            to_nack.append(ack_id)

    # Execute batch acknowledgements and nacks
    if to_ack:
        if dry_run:
            print(f"[DRY RUN] Would acknowledge {len(to_ack)} messages.")
        else:
            client.acknowledge(request={"subscription": subscription_path, "ack_ids": to_ack})

    if to_nack:
        if dry_run:
            print(f"[DRY RUN] Would nack {len(to_nack)} messages for redelivery.")
        else:
            # Modify ack deadline to 0 to trigger immediate redelivery
            client.modify_ack_deadline(
                request={
                    "subscription": subscription_path,
                    "ack_ids": to_nack,
                    "ack_deadline_seconds": 0
                }
            )

    return success_count, poison_pill_count


def run_ingestion(
    config_path: Optional[Union[str, Path]] = None,
    mock_mode: bool = False,
    dry_run: bool = True,
    cli_llm_model: Optional[str] = None,
    cli_no_llm: bool = False,
) -> Tuple[int, int]:
    """
    Prepares connections, loads configurations, and executes the ingestion process (single pass or daemon).
    """
    settings = load_pubsub_config(config_path)

    project_id = settings["project_id"]
    subscription_id = settings["subscription_id"]
    batch_size = settings["batch_size"]
    batch_timeout = settings["batch_timeout_seconds"]
    daemon_mode = settings["daemon_mode"]
    max_retries = settings["max_retries"]
    backoff = settings["retry_backoff_seconds"]

    # Override settings using CLI flags
    llm_enabled = settings["llm_enabled"] if not cli_no_llm else False
    llm_model = cli_llm_model if cli_llm_model else settings["llm_model"]
    llm_url = settings["llm_url"]

    # Select subscriber client: real or mock
    if not PUBSUB_AVAILABLE and not mock_mode:
        raise RuntimeError(
            "google-cloud-pubsub is not installed; install it or run with --mock for offline testing."
        )

    use_mock = mock_mode
    if use_mock:
        client = MockSubscriberClient(messages=generate_mock_messages())
        print("Using Mock/Simulated Pub/Sub Subscriber client.")
    else:
        client = pubsub_v1.SubscriberClient()
        print("Using live Google Cloud Pub/Sub Subscriber client.")

    subscription_path = client.subscription_path(project_id, subscription_id)
    print(f"Configured subscription path: {subscription_path}")
    print(f"Batch Size: {batch_size} | Timeout: {batch_timeout}s | Daemon Mode: {daemon_mode} | Dry Run: {dry_run}")
    print(f"Local LLM Data Structuring: {'ENABLED' if llm_enabled else 'DISABLED'} (Model: {llm_model})")

    total_success = 0
    total_poison = 0

    if daemon_mode:
        print("Starting background ingestion daemon loop. Press Ctrl+C to stop.")
        try:
            while True:
                # Poll subscription
                try:
                    response = client.pull(
                        request={"subscription": subscription_path, "max_messages": batch_size},
                        timeout=batch_timeout,
                    )
                    received = list(response.received_messages)
                except Exception as poll_err:
                    # Handle poll timeout/transient network errors
                    received = []
                    # Check for generic client/network exceptions that aren't simple timeouts
                    if "deadline exceeded" not in str(poll_err).lower():
                        print(f"Pub/Sub poll error: {poll_err}", file=sys.stderr)

                if received:
                    success, poison = process_batch(
                        client=client,
                        subscription_path=subscription_path,
                        received_messages=received,
                        config_path=config_path,
                        dry_run=dry_run,
                        max_retries=max_retries,
                        backoff_factor=backoff,
                        llm_enabled=llm_enabled,
                        llm_model=llm_model,
                        llm_url=llm_url,
                    )
                    total_success += success
                    total_poison += poison
                else:
                    # Sleep short duration when queue is empty to avoid high CPU spin in mocks
                    time.sleep(1.0)
        except KeyboardInterrupt:
            print("\nDaemon stopped by user.")
    else:
        # Single-pass execution (cron friendly)
        try:
            response = client.pull(
                request={"subscription": subscription_path, "max_messages": batch_size},
                timeout=batch_timeout,
            )
            received = list(response.received_messages)
        except Exception as poll_err:
            received = []
            print(f"Pub/Sub poll error during single-pass run: {poll_err}", file=sys.stderr)

        if received:
            total_success, total_poison = process_batch(
                client=client,
                subscription_path=subscription_path,
                received_messages=received,
                config_path=config_path,
                dry_run=dry_run,
                max_retries=max_retries,
                backoff_factor=backoff,
                llm_enabled=llm_enabled,
                llm_model=llm_model,
                llm_url=llm_url,
            )
        else:
            print("No new external events found on the subscription queue.")

    action = "processed" if dry_run else "logged"
    print(f"Ingestion pass finished. Success events {action}: {total_success} | Poison pill discards: {total_poison}")
    return total_success, total_poison


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Run the background ingestion daemon/cron service to process external events from GCP Pub/Sub."
    )
    parser.add_argument(
        "--config",
        dest="config_path",
        help=(
            "Path to config JSON. Optional. If omitted, reads from env var "
            f"{db_init.CONFIG_PATH_ENV_VAR}, then defaults to {db_init.DEFAULT_CONFIG_PATH}."
        ),
    )
    parser.add_argument(
        "--mock",
        action="store_true",
        dest="mock_mode",
        default=False,
        help="Use simulated/mock Pub/Sub messages instead of connecting to GCP (default is False).",
    )
    parser.add_argument(
        "--no-dry-run",
        action="store_false",
        dest="dry_run",
        default=True,
        help="Actually record the events to the database and acknowledge messages (default is dry-run).",
    )
    parser.add_argument(
        "--llm-model",
        dest="llm_model",
        help="Local LLM model name (e.g. 'llama3.1:8b') to override configuration settings.",
    )
    parser.add_argument(
        "--no-llm",
        action="store_true",
        dest="no_llm",
        default=False,
        help="Disable passing unstructured messages to the local LLM entirely.",
    )
    return parser.parse_args()


if __name__ == "__main__":
    args = parse_args()
    try:
        run_ingestion(
            config_path=args.config_path,
            mock_mode=args.mock_mode,
            dry_run=args.dry_run,
            cli_llm_model=args.llm_model,
            cli_no_llm=args.no_llm,
        )
    except Exception as e:
        print(f"Fatal Error: {e}", file=sys.stderr)
        sys.exit(1)
