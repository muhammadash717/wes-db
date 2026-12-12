import os
import sys
import subprocess

if os.geteuid() != 0:
    subprocess.run(["sudo", "-k"])
    os.execvp("sudo", ["sudo", sys.executable] + sys.argv)
    
import getpass
from flask import Flask
from flask_bcrypt import Bcrypt
import db_queries as dbq

app = Flask(__name__)
bcrypt = Bcrypt(app)

users_col = dbq.db["users"]

def add_user(username, password, role="analyst"):
    if users_col.find_one({"username": username}):
        print(f"\n[!] Error: User '{username}' already exists in MongoDB.")
        return

    hashed_password = bcrypt.generate_password_hash(password).decode('utf-8')
    users_col.insert_one({
        "username": username,
        "password": hashed_password,
        "role": role
    })
    print(f"\n[✓] Successfully created user '{username}' with role '{role}'.")

def get_secure_password():
    while True:
        try:
            pwd = getpass.getpass("Enter Password: ")
        except Exception:
            pwd = input("Enter Password (visible input fallback): ")

        if not pwd.strip():
            print("Password cannot be empty!")
            continue

        try:
            confirm_pwd = getpass.getpass("Confirm Password: ")
        except Exception:
            confirm_pwd = input("Confirm Password (visible input fallback): ")

        if pwd != confirm_pwd:
            print("[!] Passwords do not match. Try again.\n")
        else:
            return pwd

if __name__ == "__main__":
    print("=" * 45)
    print("      GenMongoDB User Account Creator       ")
    print("=" * 45)

    # Interactive prompt if no username is passed via CLI args
    if len(sys.argv) > 1 and sys.argv[1] == "list":
        print("\nRegistered MongoDB Users:")
        for u in users_col.find({}, {"password": 0}):
            print(f" - Username: {u['username']} | Role: {u.get('role', 'analyst')}")
        sys.exit(0)

    elif len(sys.argv) > 1 and sys.argv[1] == "create":
        username = input("\nEnter Username: ").strip()
        
        if not username:
            print("[!] Username cannot be blank.")
            sys.exit(1)

        password = get_secure_password()
        role = input("Enter Role (admin/analyst) [default: analyst]: ").strip() or "analyst"

    else:
        print("\nUsage:")
        print("  python create_user.py create  - Create a new user")
        print("  python create_user.py list    - List all users\n")
        sys.exit(1)

    add_user(username, password, role)