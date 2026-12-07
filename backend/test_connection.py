"""Test Supabase connection and check if tables exist"""
import sys
from pathlib import Path

# Add backend to path
backend_path = Path(__file__).parent
sys.path.insert(0, str(backend_path))

from infrastructure.supabase_client import SupabaseManager

def main():
    print("Testing Supabase connection...")

    try:
        mgr = SupabaseManager()
        print("✅ Connection successful!")

        # Test if tables exist
        print("\nChecking if tables exist...")
        result = mgr.list_configs()
        print(f"✅ Tables exist! Found {len(result)} configs.")

        # List existing configs
        if result:
            print("\nExisting configurations:")
            for config in result:
                print(f"  - {config['name']}: {config['description']}")
        else:
            print("\nNo configurations found yet.")

    except Exception as e:
        print(f"❌ Error: {e}")
        print("\nPossible reasons:")
        print("1. Tables not yet created (need to execute schema.sql)")
        print("2. Connection issue")
        print("3. Permission issue")

if __name__ == '__main__':
    main()
