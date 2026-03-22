import os

# Get the OpenAI API key from environment
api_key = os.getenv("OPENAI_API_KEY")

if api_key:
    print("✅ OPENAI_API_KEY is set!")
    print("Key starts with:", api_key[:5] + "…")  # just to check without exposing whole key
else:
    print("❌ OPENAI_API_KEY is not set.")