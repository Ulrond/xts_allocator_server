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

"""Tests for allocation history tracking."""



class TestAllocationHistory:
    """Test allocation history functionality."""
    
    def test_history_created_on_allocation(self, test_client, sample_devices, auth_headers_engineer, as_user):
        """Test that history record is created on allocation."""
        request, response = test_client.post(
            "/allocate_slot",
            json={
                "user": {
                    "email": "test@example.com",
                    "username": "testuser",
                    "name": "Test User"
                },
                "slot": {"id": sample_devices[0].id},
                "duration": "1h"
            },
            headers=as_user("test@example.com")
        )
        
        assert response.status == 200
        history_id = response.json["allocation_history_id"]
        
        # Check history endpoint
        request, response = test_client.get(
            f"/allocation_history?device_id={sample_devices[0].id}"
        )
        
        assert response.status == 200
        history = response.json["history"]
        assert len(history) == 1
        assert history[0]["id"] == history_id
        assert history[0]["email"] == "test@example.com"
        assert history[0]["is_active"] is True
        assert history[0]["duration_requested"] == 60
    
    def test_history_closed_on_deallocation(self, test_client, sample_devices, auth_headers_engineer, as_user):
        """Test that history record is closed on deallocation."""
        # Allocate
        test_client.post(
            "/allocate_slot",
            json={
                "user": {"email": "test@example.com"},
                "slot": {"id": sample_devices[0].id}
            },
            headers=as_user("test@example.com")
        )
        
        # Deallocate
        test_client.post(
            "/deallocate_slot",
            json={
                "user": {"email": "test@example.com"},
                "slot": {"id": sample_devices[0].id}
            },
            headers=as_user("test@example.com")
        )
        
        # Check history
        request, response = test_client.get(
            f"/allocation_history?device_id={sample_devices[0].id}"
        )
        
        assert response.status == 200
        history = response.json["history"]
        assert len(history) == 1
        assert history[0]["is_active"] is False
        assert history[0]["end_time"] is not None
        assert history[0]["duration_actual"] is not None
    
    def test_history_filter_by_email(self, test_client, sample_devices, auth_headers_engineer, as_user):
        """Test filtering history by email."""
        # Create allocations with different users
        test_client.post(
            "/allocate_slot",
            json={
                "user": {"email": "user1@example.com"},
                "slot": {"id": sample_devices[0].id}
            },
            headers=as_user("user1@example.com")
        )
        test_client.post(
            "/deallocate_slot",
            json={
                "user": {"email": "user1@example.com"},
                "slot": {"id": sample_devices[0].id}
            },
            headers=as_user("user1@example.com")
        )
        
        test_client.post(
            "/allocate_slot",
            json={
                "user": {"email": "user2@example.com"},
                "slot": {"id": sample_devices[1].id}
            },
            headers=as_user("user2@example.com")
        )
        
        # Filter by user1
        request, response = test_client.get(
            "/allocation_history?email=user1@example.com"
        )
        
        assert response.status == 200
        history = response.json["history"]
        assert len(history) == 1
        assert history[0]["email"] == "user1@example.com"
    
    def test_history_limit(self, test_client, sample_devices, auth_headers_engineer, as_user):
        """Test history result limiting."""
        # Create multiple allocations
        for i in range(5):
            test_client.post(
                "/allocate_slot",
                json={
                    "user": {"email": f"user{i}@example.com"},
                    "slot": {"id": sample_devices[0].id}
                },
                headers=as_user(f"user{i}@example.com")
            )
            test_client.post(
                "/deallocate_slot",
                json={
                    "user": {"email": f"user{i}@example.com"},
                    "slot": {"id": sample_devices[0].id}
                },
                headers=as_user(f"user{i}@example.com")
            )
        
        # Request with limit
        request, response = test_client.get("/allocation_history?limit=3")
        
        assert response.status == 200
        history = response.json["history"]
        assert len(history) == 3
