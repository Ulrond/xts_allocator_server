#****************************************************************************
# *
# * If not stated otherwise in this file or this component's LICENSE file
# * the following copyright and licenses apply:
# *
# * Copyright 2026 RDK Management
# *
# * Licensed under the Apache License, Version 2.0 (the "License");
# * you may not use this file except in compliance with the License.
# * You may obtain a copy of the License at
# *
# *
# * http://www.apache.org/licenses/LICENSE-2.0
# *
# * Unless required by applicable law or agreed to in writing, software
# * distributed under the License is distributed on an "AS IS" BASIS,
# * WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# * See the License for the specific language governing permissions and
# * limitations under the License.
# *
#****************************************************************************

"""Tests for device CRUD operations."""



class TestDeviceListings:
    """Test device listing endpoints."""
    
    def test_list_all_slots(self, test_client, sample_devices):
        """Test listing all devices."""
        request, response = test_client.get("/list_slots")
        
        assert response.status == 200
        data = response.json
        assert "slots" in data
        assert len(data["slots"]) == 4
        
        # Verify structure
        slot = data["slots"][0]
        assert "slot_id" in slot
        assert "rackName" in slot
        assert "slotName" in slot
        assert "platform" in slot
        assert "target_id" in slot
        assert "state" in slot
    
    def test_list_slots_filter_platform(self, test_client, sample_devices):
        """Test filtering slots by platform."""
        request, response = test_client.post(
            "/list_slots",
            json={"platform": "Cisco"}
        )
        
        assert response.status == 200
        slots = response.json["slots"]
        assert len(slots) == 2  # Two Cisco devices
        assert all(slot["platform"] == "Cisco" for slot in slots)
    
    def test_list_slots_filter_tags(self, test_client, sample_devices):
        """Test filtering slots by tags."""
        request, response = test_client.post(
            "/list_slots",
            json={"tags": ["network"]}
        )
        
        assert response.status == 200
        slots = response.json["slots"]
        assert len(slots) >= 2
        assert all("network" in slot["tags"] for slot in slots)

    def test_list_slots_filter_labels_alias(self, test_client, sample_devices):
        """Test filtering slots by labels alias."""
        request, response = test_client.post(
            "/list_slots",
            json={"labels": ["network"]}
        )

        assert response.status == 200
        slots = response.json["slots"]
        assert len(slots) >= 2
        assert all("network" in slot["labels"] for slot in slots)


class TestDeviceCRUD:
    """Test device CRUD operations."""
    
    def test_add_device(self, test_client, sample_racks, auth_headers_engineer):
        """Test adding a new device."""
        request, response = test_client.post(
            "/add_slot",
            json={
                "rackName": sample_racks[0].name,
                "slotName": "NewSlot",
                "platform": "TestPlatform",
                "tags": ["test", "new"],
                "description": "Test device"
            },
            headers=auth_headers_engineer
        )
        
        assert response.status == 201
        assert "slot_id" in response.json
        assert response.json["message"] == "Slot added successfully"
    
    def test_add_device_missing_required(self, test_client, sample_racks, auth_headers_engineer):
        """Test adding device without required fields."""
        request, response = test_client.post(
            "/add_slot",
            json={"platform": "TestPlatform"},
            headers=auth_headers_engineer
        )
        
        assert response.status == 400
        assert "Missing required fields" in response.json["error"]

    def test_add_device_with_labels_and_slot_contents(self, test_client, sample_racks, auth_headers_engineer):
        """Test adding a device using labels + slot_contents aliases."""
        _, response = test_client.post(
            "/add_slot",
            json={
                "rackName": sample_racks[0].name,
                "slotName": "FeatureSlot",
                "platform": "Pi4",
                "labels": ["camera", "ir", "fan"],
                "slot_contents": ["pi4", "amp", "fan", "camera", "IR Blaster Ollemxi"]
            },
            headers=auth_headers_engineer
        )

        assert response.status == 201
        slot_id = response.json["slot_id"]

        _, list_response = test_client.get("/list_slots")
        created = next(s for s in list_response.json["slots"] if s["slot_id"] == slot_id)
        assert "camera" in created["labels"]
        assert any("ollemxi" in str(item).lower() for item in created["slot_contents"])
    
    def test_update_device(self, test_client, sample_devices, auth_headers_engineer):
        """Test updating device information."""
        request, response = test_client.post(
            "/update_slot",
            json={
                "slot_id": sample_devices[0].id,
                "platform": "UpdatedPlatform",
                "description": "Updated description"
            },
            headers=auth_headers_engineer
        )
        
        assert response.status == 200
        assert "updated successfully" in response.json["message"]

    def test_update_device_labels_and_external_equipment(self, test_client, sample_devices, auth_headers_engineer):
        """Test updating labels and external equipment metadata."""
        _, response = test_client.post(
            "/update_slot",
            json={
                "slot_id": sample_devices[0].id,
                "labels": ["hdmi", "camera"],
                "external_equipment": [{"type": "camera", "name": "Axis"}]
            },
            headers=auth_headers_engineer
        )
        assert response.status == 200

        _, list_response = test_client.get("/list_slots")
        updated = next(s for s in list_response.json["slots"] if s["slot_id"] == sample_devices[0].id)
        assert "camera" in updated["labels"]
        assert updated["external_equipment"][0]["type"] == "camera"

    def test_update_device_configuration(self, test_client, sample_devices, auth_headers_engineer):
        """A slot's configuration is stored and listed back."""
        _, before = test_client.get("/list_slots")
        slot = next(s for s in before.json["slots"] if s["slot_id"] == sample_devices[0].id)
        assert slot["configuration"] == {}

        config = {"hdmi": {"port": 2}, "power": "pdu-3"}
        _, response = test_client.post(
            "/update_slot",
            json={"slot_id": sample_devices[0].id, "configuration": config},
            headers=auth_headers_engineer
        )
        assert response.status == 200

        _, after = test_client.post("/list_slots", json={"platform": sample_devices[0].platform})
        updated = next(s for s in after.json["slots"] if s["slot_id"] == sample_devices[0].id)
        assert updated["configuration"] == config

    def test_update_nonexistent_device(self, test_client, sample_devices, auth_headers_engineer):
        """Test updating non-existent device."""
        request, response = test_client.post(
            "/update_slot",
            json={
                "slot_id": 99999,
                "platform": "Test"
            },
            headers=auth_headers_engineer
        )
        
        assert response.status == 404
        assert "not found" in response.json["error"]
    
    def test_delete_device(self, test_client, sample_devices, auth_headers_engineer):
        """Test deleting a device."""
        request, response = test_client.post(
            "/delete_slot",
            json={"slot_id": sample_devices[0].id},
            headers=auth_headers_engineer
        )
        
        assert response.status == 200
        assert "deleted successfully" in response.json["message"]
    
    def test_delete_nonexistent_device(self, test_client, sample_devices, auth_headers_engineer):
        """Test deleting non-existent device."""
        request, response = test_client.post(
            "/delete_slot",
            json={"slot_id": 99999},
            headers=auth_headers_engineer
        )
        
        assert response.status == 404
        assert "not found" in response.json["error"]
