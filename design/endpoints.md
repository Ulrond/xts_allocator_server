# Endpoints Documentation

---

## 1. Allocate Slot

### `POST /allocate_slot`

**Description:**  
Allocates a free device slot based on the provided criteria (e.g., slot ID or
platform).

**Request Parameters:**

- **`user`** (object):  
  Contains user details.  
  - **`email`** (string): The email of the user requesting the allocation.

- **`slot`** (object):  
  Contains slot search criteria.  
  - **`id`** (integer, optional): The specific slot ID to allocate.  
  - **`platform`** (string, optional): The platform type to allocate a slot from.  
  - **`tags`** (list of strings, optional): Tags to filter the slot.

- **`config`** (string, optional): One of the slot's [named configurations](#setup-file). Its default when left out. `/allocate_permanent` takes it too.

**Response:**

- **Success (200):**

  ```json
  {
      "message": "Slot allocated",
      "slot_info": "Slot ID: 123",
      "id": 123
  }
  ```

- **Error (400):**

  ```json
  {
      "message": "Either 'id' or 'platform' must be provided"
  }
  ```

- **Error (404):**

  ```json
  {
      "message": "Slot unavailable"
  }
  ```

---

## 2. Deallocate Slot

### `POST /deallocate_slot`

**Description:**  
Frees an allocated device slot. Only the user who allocated the slot can
deallocate it.

**Request Parameters:**

- **`user`** (object):  
  Contains user details.  
  - **`email`** (string): The email of the user requesting the allocation.

- **`slot`** (object):  
  Contains slot search criteria.  
  - **`id`** (integer, optional): The specific slot ID to allocate.

**Response:**

- **Success (200):**

  ```json
  {
      "message": "Slot 123 is now free"
  }
  ```

- **Error (403):**

  ```json
  {
      "message": "Unauthorized: Email mismatch"
  }
  ```

- **Error (404):**

  ```json
  {
      "message": "Slot not found"
  }
  ```

---

## 3. List All Slots

### `GET /list_slots`

**Description:**  
Retrieves a list of all device slots, regardless of their allocation state.

**Request Parameters:**

- None

**Response:**

- **Success (200):**
  Lists the slots.

---

## 4. List Slots with Filters

### `POST /list_slots`

**Description:**  
Filters and retrieves device slots based on the provided criteria.

**Request Parameters:**

- **`platform`** (string, optional): Filter slots by platform type.
- **`description`** (string, optional): Search for slots containing the
  given string in their description.
- **`tags`** (list of strings, optional): Filter slots by matching tags.

**Response:**

- **Success (200):**
  Lists the slots that match the criteria

---

## 5. Add Slot

### `POST /add_slot`

**Description:**  
Adds a new slot in the database.

**Request Parameters:**

- **`rackName`** (string, required); The rack where the slot is located.
- **`platform`** (string, optional): The platform associated with the slot.
- **`description`** (string, optional): Additional details about the slot.
- **`tags`** (list of strings, optional): Tags associated with the slots.
- **`state`** (string, optional, default: "free"): The state of the slot
  ("free" or "allocated").
- **`owner_email`** (string, optional): The email of the owner (if allocated).
- **`device_config`** (object or string, optional): The [device configuration](#device-configuration).

**Response:**

- **Success (201):**

  ```json
  {
      "message": "Slot added successfully."
  }
  ```

- **Error (400):**

  ```json
  {
      "message": "Missing required fields: rackName and slotName."
  }
  ```

- **Error (500):**

  ```json
  {
      "message": "Database error message."
  }
  ```

---

## 6. Update Slot

### `POST /update_slot`

**Description:**  
Updates an existing slot's details based on the provided slot_id. Only
specified fields will be updated.

**Request Parameters:**

- **`slot_id`** (integer, required): The ID of the slot to update.
- **`rackName`** (string, required); The new rack name.
- **`platform`** (string, optional): The updated platform.
- **`description`** (string, optional): The updated description.
- **`tags`** (list of strings, optional): The updated list of tags.
- **`state`** (string, optional, default: "free"): The new state of the
  slot ("free" or "allocated").
- **`owner_email`** (string, optional): The updated owner email (if allocated).
- **`device_config`** (object or string, optional): The [device configuration](#device-configuration). `null` clears it, and the reply holds what was kept.

**Response:**

- **Success (200):**

  ```json
  {
      "message": "Slot updated successfully."
  }
  ```

- **Error (400):**

  ```json
  {
      "message": "Slot id is required."
  }
  ```

- **Error (404):**

  ```json
  {
      "message": "Slot not found."
  }
  ```

- **Error (500):**

  ```json
  {
      "message": "Database error message."
  }
  ```

### Device configuration

What a client needs to know of the box beyond its address, kept with its slot. It is one of:

- a mapping, as JSON or as YAML text, of at most 64 KiB and without YAML aliases;
- the `http` or `https` address of a file that holds one. The server never fetches it: the client does.

```yaml
soc_vendor: example
test:
  streams:
    - name: News in HLS
      address: https://streams.example.com/news/main.m3u8
```

| Where | What it holds, while the slot is held |
| --- | --- |
| The reply of `/allocate_slot`, `/allocate_permanent` and `/borrow_slot` | `device_config` |
| `/export/raft_config` | `allocations[].device.device_config` |
| `/export/python_raft_config` | `device_config.devices[].device_config` |
| `/export/python_raft_device_profile` | `deviceConfig.devices.<cpe>.device_config`; a mapping is also laid over `legacyDeviceConfig.<cpe>`, key by key |

It is `null` when the slot has none, and in an export when nobody holds the slot. The slot lists never show it. The exports need no login, so it must hold no password.

`xts allocator set_device_config <slot_id> <YAML file | address | --clear>` sets it.

### Setup file

One YAML file names the stream servers, the configurations, the platforms, and the boxes that use them.

```yaml
streamers:
  lab-a:
    address: https://streams-a.example.com/
    streams:
      - {name: News in HLS, path: news/main.m3u8}
  holder:
    address: http://localhost:8080/   # the computer of whoever has the box
    streams:
      - {name: My build in HLS, path: build/main.m3u8}

configs:
  playback:
    streamers: [lab-a]
  soak:
    streamers: [lab-a]
    device_config: {soc_vendor: example}

platforms:
  reference-a:                       # every box with this platform
    device_config:
      test:
        profile: {repo: https://git.example.com/profiles, path: reference-a, version: 1.2.0}

boxes:
  rack-1/slot-1: {platform: reference-a, configs: [playback, soak], default: playback}
  desk/vm-1: {streamers: [holder]}
```

- **What a box is given:** its configuration, then the streams of that configuration's servers and of its own, in `device_config.test.streams`. Its own `device_config` is laid over the named one. Two streams of one name are told apart by their server: `News (lab-b)`.
- **What a platform is given** is in the `python_raft_device_profile` export, in its `platformProfiles` and under each of its boxes in `legacyDeviceConfig`, where the box's own is laid over it. `test_profile` in the request goes before the platform's.
- **`test.profile`** is where the HAL profiles are. The server gives it out as it is: one path for python_raft, or a place or a list that the client reads.
- **The file is the whole setup.** A server, configuration or platform it leaves out is removed, and a box it leaves out loses its configurations and streams. No box is deleted, and a field left out of a box keeps its value.
- **A box not on the server** is added when it has a `platform`. Without one the file is refused, as the name may be a slip.
- **A box may also have** `description`, `tags`, `make`, `model`, `host_ipv4`, `control_uris`, `external_equipment` and `device_config`.
- **A file with a fault** changes nothing, and the reply names every fault.
- **A `localhost` address** is given out as it is. The client that took the box passes those streams on to it.
- **No passwords:** the streams of a held box are in the exports, which need no login.

| To | Use |
| --- | --- |
| See what a file would change | `xts allocator setup_load <file>`, or `POST /setup` with `{"setup": "<YAML>", "apply": false}` |
| Load it | the same with `--yes`, or `"apply": true` |
| Save the setup the server has | `xts allocator setup_show > <file>`, or `GET /setup` |
| Start the server on one | `./run.sh start <file>`, or `XTS_SETUP_FILE=<file>` |
| Allocate with a configuration | `xts allocator alloc <box> 2h soak`, or `config` in the allocation |

The dashboard, at `/dashboard`, sets up the same stream servers once an admin signs in. These are its routes:

| Route | For | Does |
| --- | --- | --- |
| `GET /stream_servers` | Any login | Lists them, with the boxes and configurations that use each |
| `POST /stream_servers` | Admin | Adds one: `name`, `address`, `streams`, and `boxes` as slot ids |
| `PUT /stream_servers/<id>`, `DELETE /stream_servers/<id>` | Admin | Changes or removes one, for every box that uses it |
| `POST /set_streamers` | Admin | Chooses a box's own: `slot_id`, `streamers` |
| `POST /test_stream_server` | Admin | Tests an `address` and its `streams`, saved or not |

A test fetches each playlist or manifest from the allocator, then a part of the stream. It shows that the allocator reaches them, not that the box does. A server on the computer of whoever has the box is tested by the page, from the computer it is open on.

`/setup` needs an admin. A server started on a file loads it at every start, over what was changed since, and does not start if it has a fault.

---

## 7. Delete Slot

### `POST /delete_slot`

**Description:**  
Deletes an existing slot from the database based on the provided slot_id.

**Request Parameters:**

- **`slot_id`** (integer, required): The ID of the slot to delete.

**Response:**

- **Success (200):**

  ```json
  {
      "message": "Slot deleted successfully."
  }
  ```

- **Error (400):**

  ```json
  {
      "message": "Slot id is required."
  }
  ```

- **Error (404):**

  ```json
  {
      "message": "Slot not found."
  }
  ```

- **Error (500):**

  ```json
  {
      "message": "Database error message."
  }
  ```

---

## 8. Export Allocator-Optimized Config

### `GET /export/raft_config`

**Description:**  
Export allocator-optimized YAML configuration for allocated devices. This format is optimized for XTS allocator integration with unified structure combining device, rack, and allocation metadata.

**Query Parameters:**
- **`allocation_id`** (integer, optional): Device ID to export config for.
- **`owner_email`** (string, optional): Filter by owner email.

**Note:** Either `allocation_id` or `owner_email` must be provided.

**Response:**
- **Success (200):**
  Returns YAML content with `application/x-yaml` content type.
  
  Example structure:
  ```yaml
  version: "1.0"
  generated_at: "2026-02-05T15:21:42Z"
  allocator:
    server_url: "http://localhost:5000"
    api_version: "v1"
  allocations:
    - allocation_id: 1
      allocation_expiry: "2026-02-05T16:21:42Z"
      owner_email: "user@example.com"
      state: "allocated"
      device:
        id: 1
        platform: "Cisco"
        network:
          host_ipv4: "192.168.1.100"
        control_uris: {}
      rack:
        name: "Rack1"
        location: "Lab A"
        slot_name: "Slot1"
  ```

- **Error (400/404/500):** JSON error response

---

## 9. Export Python RAFT Compatible Config

### `GET /export/python_raft_config`

**Description:**  
Export python_raft-compatible manual format configuration for allocated devices. Follows existing rack_config.yml + device_config.yml structure.

**Query Parameters:**
- **`allocation_id`** (integer, optional): Device ID to export config for.
- **`owner_email`** (string, optional): Filter by owner email.

**Note:** Either `allocation_id` or `owner_email` must be provided.

**Response:**
- **Success (200):**
  Returns YAML content with `application/x-yaml` content type.
  
  Example structure:
  ```yaml
  rack_config:
    version: "1.0"
    racks:
      - name: "Rack1"
        location: "Lab A"
        slots:
          - slot_name: "Slot1"
            device_id: 1
  device_config:
    version: "1.0"
    devices:
      - id: 1
        name: "Rack1_Slot1"
        platform: "Cisco"
        network:
          host_ipv4: "192.168.1.100"
        allocation:
          owner: "user@example.com"
  ```

- **Error (400/404/500):** JSON error response

---

## 10. Allocation History

### `GET /allocation_history`

**Description:**  
Retrieve allocation history records with optional filters. Tracks all allocation and deallocation events for audit trail and compliance.

**Query Parameters:**
- **`device_id`** (integer, optional): Filter by specific device ID.
- **`email`** (string, optional): Filter by user email.
- **`start_date`** (string, optional): Filter records from this date (ISO format: 2026-02-01).
- **`end_date`** (string, optional): Filter records until this date (ISO format).
- **`limit`** (integer, optional, default: 100): Maximum number of records to return.

**Response:**
- **Success (200):**
  Returns JSON with history records.
  
  Example:
  ```json
  {
    "count": 2,
    "history": [
      {
        "id": 1,
        "device_id": 2,
        "device_name": "Rack2_Slot2",
        "platform": "Dell",
        "user": "testuser",
        "email": "test@example.com",
        "name": "Test User",
        "start_time": "2026-02-05T15:44:06Z",
        "end_time": "2026-02-05T17:44:06Z",
        "duration_requested": 120,
        "duration_actual": 120,
        "state_before": "free",
        "state_after": "free",
        "software_version": "v2.1.0",
        "is_active": false
      }
    ]
  }
  ```

- **Error (400):** Invalid parameter format
- **Error (500):** Server error

**Notes:**
- Records are ordered by most recent first
- `is_active: true` indicates allocation is still active (not yet deallocated)
- `duration_actual` is calculated from start_time to end_time in minutes
- History records are automatically created on allocate and closed on deallocate

---
