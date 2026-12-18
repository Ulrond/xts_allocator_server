import os
import sys

# Run from anywhere: the project root holds models.py and config.py.
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from models import SessionLocal, Device, Rack, AllocationHistory, TestExecution  # noqa: E402

def populate_database():
    session = SessionLocal()
    try:
        # Clear existing data for a clean start; nothing is committed until
        # the new inventory is in, so a failure leaves the old one intact.
        session.query(TestExecution).delete()
        session.query(AllocationHistory).delete()
        session.query(Device).delete()
        session.query(Rack).delete()

        # Add sample racks first
        racks = [
            Rack(name="Rack1", location="Lab A", building="Building 1"),
            Rack(name="Rack2", location="Lab B", building="Building 1"),
            Rack(name="Rack3", location="Lab C", building="Building 2"),
        ]
        session.add_all(racks)
        session.flush()  # assign ids; sequences are not reset by DELETE

        # Add sample devices
        devices = [
            Device(rack_id=racks[0].id, slot_name="Slot1", description="Device in Rack1", tags="network,router", platform="Cisco", state="free"),
            Device(rack_id=racks[1].id, slot_name="Slot2", description="Device in Rack2", tags="storage,backup", platform="Dell", state="free"),
            Device(rack_id=racks[2].id, slot_name="Slot3", description="Test device", tags="test,lab", platform="HP", state="free"),
        ]
        session.add_all(devices)
        session.commit()
        print("Database seeded successfully!")
    except Exception as e:
        print(f"Error seeding database: {e}")
        session.rollback()
    finally:
        session.close()

if __name__ == "__main__":
    populate_database()
