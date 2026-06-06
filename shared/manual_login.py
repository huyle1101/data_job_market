import os
import asyncio
import nodriver as uc

current_dir = os.path.dirname(os.path.abspath(__file__))
profile_path = os.path.abspath(os.path.join(current_dir, "user_profile", "linkedin"))

async def manual_login_setup():
    print(f"Launching browser using profile path: {profile_path}")
    
    browser = await uc.start(
        headless=False,
        user_data_dir=profile_path
    )
    
    await browser.get("https://www.linkedin.com/login")
    
    # Let the user control when to proceed instead of relying on fragile URL checks
    print("\n" + "="*50)
    print("ACTION REQUIRED:")
    print("1. Please log in manually in the Chrome window.")
    print("2. Solve any CAPTCHAs.")
    print("3. Once you see your LinkedIn feed, come back here and press ENTER.")
    print("="*50 + "\n")
    
    # This pauses the Python script until you hit Enter in the terminal
    await asyncio.to_thread(input, "Press ENTER here when done... ")
        
    print("Success! Your session is saved. Closing browser...")
    await browser.stop()

if __name__ == "__main__":
    asyncio.run(manual_login_setup())