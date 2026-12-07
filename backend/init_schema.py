"""Execute schema.sql to create all database tables"""
import os
import sys
from pathlib import Path
from dotenv import load_dotenv

# Load environment variables
env_path = Path(__file__).parent.parent / '.env.supabase'
load_dotenv(env_path)

# Import httpx for direct REST API calls
import httpx

def execute_sql_via_api():
    """Execute SQL via Supabase REST API"""
    url = os.getenv('SUPABASE_URL')
    service_role_key = os.getenv('SUPABASE_SERVICE_ROLE_KEY')

    if not url or not service_role_key:
        print("❌ Missing SUPABASE_URL or SUPABASE_SERVICE_ROLE_KEY")
        return False

    # Read schema.sql
    schema_path = Path(__file__).parent / 'database' / 'schema.sql'
    with open(schema_path, 'r', encoding='utf-8') as f:
        sql = f.read()

    # Supabase doesn't expose SQL execution via REST API
    # We need to use PostgreSQL connection string
    print("⚠️  Cannot execute SQL via REST API")
    print("\nThe Python Supabase client doesn't support DDL operations.")
    print("Please execute schema.sql manually using one of these methods:")
    print("\n1. Supabase Dashboard (Recommended):")
    print(f"   Visit: {url.replace('https://', 'https://supabase.com/dashboard/project/').replace('.supabase.co', '')}/sql/new")
    print("   Copy the contents of backend/database/schema.sql")
    print("   Paste and click 'Run'")
    print("\n2. Or use psql command-line tool:")
    print("   psql <connection_string> -f backend/database/schema.sql")

    return False

def main():
    print("=" * 80)
    print("📋 Initializing Supabase Database Schema")
    print("=" * 80)

    success = execute_sql_via_api()

    if not success:
        print("\n" + "=" * 80)
        print("Manual execution required. See instructions above.")
        print("=" * 80)

if __name__ == '__main__':
    main()
