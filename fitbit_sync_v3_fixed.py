import json
from pathlib import Path
import requests
import datetime
import time
from google.oauth2 import service_account
from googleapiclient.discovery import build

# Configuration
SPREADSHEET_ID = '17Wxa8mSdnV6vfHQnZj2lgjKk9wPJOpYg8w35NzyFA6w'
TARGET_SHEET_NAME = 'FITBIT_API'
BASE_DIR = Path(__file__).resolve().parent
SERVICE_ACCOUNT_FILE = BASE_DIR / 'service_account.json'
FITBIT_TOKENS_FILE = BASE_DIR / 'fitbit_tokens.json'
CLIENT_ID = '23TTCV'
CLIENT_SECRET = '6c68f5e20bb4d81680e92c863c1113ed'

# Scope for Google Sheets
SCOPES = ['https://www.googleapis.com/auth/spreadsheets']


def ensure_required_files():
    missing = []
    for path in (SERVICE_ACCOUNT_FILE, FITBIT_TOKENS_FILE):
        if not path.exists():
            missing.append(str(path))
    if missing:
        raise FileNotFoundError(
            "Missing required file(s): " + ", ".join(missing)
        )

def get_google_service():
    ensure_required_files()
    creds = service_account.Credentials.from_service_account_file(
        str(SERVICE_ACCOUNT_FILE), scopes=SCOPES)
    service = build('sheets', 'v4', credentials=creds)
    return service

def load_fitbit_tokens():
    ensure_required_files()
    with open(FITBIT_TOKENS_FILE, 'r', encoding='utf-8') as f:
        return json.load(f)

def save_fitbit_tokens(tokens):
    with open(FITBIT_TOKENS_FILE, 'w', encoding='utf-8') as f:
        json.dump(tokens, f)

def refresh_fitbit_token(tokens):
    print("Refreshing Fitbit token...")
    url = "https://api.fitbit.com/oauth2/token"
    auth_header = requests.auth.HTTPBasicAuth(CLIENT_ID, CLIENT_SECRET)
    data = {
        'grant_type': 'refresh_token',
        'refresh_token': tokens['refresh_token']
    }
    response = requests.post(url, auth=auth_header, data=data)
    if response.status_code == 200:
        new_tokens = response.json()
        if 'user_id' in tokens and 'user_id' not in new_tokens:
            new_tokens['user_id'] = tokens['user_id']
        save_fitbit_tokens(new_tokens)
        return new_tokens
    else:
        print(f"Failed to refresh token: {response.text}")
        raise Exception("Could not refresh Fitbit token")

def get_fitbit_data(date_str, tokens):
    headers = {'Authorization': f"Bearer {tokens['access_token']}"}
    
    # 1. Activities (Steps, Zone Mins)
    activities_url = f"https://api.fitbit.com/1/user/-/activities/date/{date_str}.json"
    r_act = requests.get(activities_url, headers=headers)
    
    if r_act.status_code == 401:
        tokens = refresh_fitbit_token(tokens)
        headers = {'Authorization': f"Bearer {tokens['access_token']}"}
        r_act = requests.get(activities_url, headers=headers)
    
    if r_act.status_code != 200:
        print(f"Error fetching activities for {date_str}: {r_act.text}")
        return None, tokens

    act_data = r_act.json()
    summary = act_data.get('summary', {})
    
    steps = summary.get('steps', 0)
    
    # New logic for Zone Minutes using the dedicated Active Zone Minutes endpoint
    azm_url = f"https://api.fitbit.com/1/user/-/activities/active-zone-minutes/date/{date_str}/1d.json"
    r_azm = requests.get(azm_url, headers=headers)
    zone_mins = 0
    if r_azm.status_code == 200:
        azm_data = r_azm.json()
        try:
            if 'activities-active-zone-minutes' in azm_data and len(azm_data['activities-active-zone-minutes']) > 0:
                zone_mins = azm_data['activities-active-zone-minutes'][0].get('value', {}).get('activeZoneMinutes', 0)
        except (KeyError, IndexError):
            zone_mins = 0
    elif r_azm.status_code == 429:
        print(f"Rate limit hit fetching AZM for {date_str}.")
    else:
        print(f"Warning: Failed to fetch AZM for {date_str}. Status: {r_azm.status_code}")

    # 2. Heart Rate (Resting)
    hr_url = f"https://api.fitbit.com/1/user/-/activities/heart/date/{date_str}/1d.json"
    r_hr = requests.get(hr_url, headers=headers)
    rhr = 0
    if r_hr.status_code == 200:
        hr_data = r_hr.json()
        try:
            # Ensure the path to restingHeartRate is valid and value is a number
            if hr_data.get('activities-heart') and len(hr_data['activities-heart']) > 0:
                hr_value = hr_data['activities-heart'][0].get('value')
                if hr_value and isinstance(hr_value, dict):
                    resting_hr = hr_value.get('restingHeartRate')
                    if isinstance(resting_hr, (int, float)):
                        rhr = resting_hr
        except (KeyError, IndexError):
            rhr = 0 # Default to 0 if structure is unexpected

    # 3. Sleep (Total Minutes, REM, Deep, Light, Bedtime, Wake Time, Time Awake)
    sleep_url = f"https://api.fitbit.com/1.2/user/-/sleep/date/{date_str}.json"
    r_sleep = requests.get(sleep_url, headers=headers)
    
    sleep_mins = 0
    rem_mins = 0
    deep_mins = 0
    light_mins = 0
    sleep_score = 0
    start_time = ""
    end_time = ""
    awake_mins = 0
    
    if r_sleep.status_code == 200:
        sleep_data = r_sleep.json()
        sleep_entries = sleep_data.get('sleep', [])

        if sleep_entries:
            # Sum all sleep sessions for the date, including naps.
            # Bedtime, wake time, and sleep score still come from the primary sleep session.
            for sleep_entry in sleep_entries:
                sleep_mins += sleep_entry.get('minutesAsleep', 0) or 0
                awake_mins += sleep_entry.get('minutesAwake', 0) or 0

                stages = sleep_entry.get('levels', {}).get('summary', {})
                if isinstance(stages, dict):
                    rem_mins += stages.get('rem', {}).get('minutes', 0) or 0
                    deep_mins += stages.get('deep', {}).get('minutes', 0) or 0
                    light_mins += stages.get('light', {}).get('minutes', 0) or 0

            # Prefer Fitbit's explicit primary sleep flag. Fall back to longest session.
            main_sleep = next(
                (entry for entry in sleep_entries if entry.get('isMainSleep') is True),
                None
            )
            if main_sleep is None:
                main_sleep = max(
                    sleep_entries,
                    key=lambda entry: entry.get('minutesAsleep', 0) or 0
                )

            if main_sleep:
                start_time = main_sleep.get('startTime', "") # ISO timestamp
                end_time = main_sleep.get('endTime', "")   # ISO timestamp

                # Format times to HH:MM if present
                if start_time:
                    try:
                        dt_start = datetime.datetime.fromisoformat(start_time)
                        start_time = dt_start.strftime("%H:%M")
                    except:
                        pass

                if end_time:
                    try:
                        dt_end = datetime.datetime.fromisoformat(end_time)
                        end_time = dt_end.strftime("%H:%M")
                    except:
                        pass

                sleep_score = main_sleep.get('efficiency', 0)

    # 4. HRV (Daily RMSSD)
    hrv_url = f"https://api.fitbit.com/1/user/-/hrv/date/{date_str}.json"
    r_hrv = requests.get(hrv_url, headers=headers)
    hrv_rmssd = 0
    
    if r_hrv.status_code == 200:
        hrv_data = r_hrv.json()
        # Robustly get dailyRmssd, checking for existence and type
        if 'hrv' in hrv_data and isinstance(hrv_data['hrv'], list) and len(hrv_data['hrv']) > 0:
            hrv_entry = hrv_data['hrv'][0]
            if 'value' in hrv_entry and isinstance(hrv_entry['value'], dict):
                daily_rmssd_value = hrv_entry['value'].get('dailyRmssd')
                # Ensure the value is a number before assigning
                if isinstance(daily_rmssd_value, (int, float)):
                    hrv_rmssd = daily_rmssd_value
                else:
                    hrv_rmssd = 0 # Default to 0 if not a valid number
            else:
                hrv_rmssd = 0 # Default to 0 if 'value' is not a dict
        else:
            hrv_rmssd = 0 # Default to 0 if 'hrv' is missing, not a list, or empty

    # Returning data in the order of the new headers
    return [
        date_str, # DATE
        steps, # STEPS
        zone_mins, # ZONE MINUTES
        rhr, # RHR
        hrv_rmssd, # HRV (MS)
        sleep_mins, # SLEEP MINUTES
        deep_mins, # DEEP SLEEP
        rem_mins, # REM SLEEP
        light_mins, # LIGHT SLEEP
        awake_mins, # TIME AWAKE
        sleep_score, # SLEEP SCORE
        start_time, # BED TIME
        end_time    # WAKE TIME
    ], tokens

def ensure_sheet_exists(service):
    # Check if target sheet exists
    result = service.spreadsheets().get(spreadsheetId=SPREADSHEET_ID).execute()
    sheet_exists = False
    for sheet in result.get('sheets', []):
        if sheet['properties']['title'] == TARGET_SHEET_NAME:
            sheet_exists = True
            break
            
    if not sheet_exists:
        print(f"Creating sheet: {TARGET_SHEET_NAME}")
        req = {
            "requests": [{
                "addSheet": {
                    "properties": {
                        "title": TARGET_SHEET_NAME
                    }
                }
            }]
        }
        service.spreadsheets().batchUpdate(
            spreadsheetId=SPREADSHEET_ID, body=req).execute()

def ensure_headers(service):
    ensure_sheet_exists(service)
    
    headers = [
        ['DATE', 'STEPS', 'ZONE MINUTES', 'RHR', 'HRV (MS)', 'SLEEP MINUTES', 'DEEP SLEEP', 'REM SLEEP', 'LIGHT SLEEP', 'TIME AWAKE', 'SLEEP SCORE', 'BED TIME', 'WAKE TIME']
    ]
    # Update header row by overwriting A1:M1 to match the 13 columns
    service.spreadsheets().values().update(
        spreadsheetId=SPREADSHEET_ID, range=f"{TARGET_SHEET_NAME}!A1:M1",
        valueInputOption="RAW", body={'values': headers}).execute()

def sync():
    print(f'Script folder: {BASE_DIR}')
    print(f'Using service account file: {SERVICE_ACCOUNT_FILE}')
    print(f'Using Fitbit tokens file: {FITBIT_TOKENS_FILE}')

    service = get_google_service()
    tokens = load_fitbit_tokens()
    
    ensure_headers(service)
    
    # Get existing data to map dates to row numbers
    result = service.spreadsheets().values().get(
        spreadsheetId=SPREADSHEET_ID, range=f"{TARGET_SHEET_NAME}!A:A", 
        valueRenderOption='UNFORMATTED_VALUE').execute()
    
    existing_dates_map = {}
    if 'values' in result:
        for i, row in enumerate(result['values']):
            if row and isinstance(row[0], (int, float)): # Check for numeric serial date
                existing_dates_map[int(row[0])] = i + 1  # 1-based index
    
    # Date Range: Yesterday and Today
    end_date = datetime.date.today()
    start_date = end_date - datetime.timedelta(days=1)
    delta = 2
    
    rows_to_append = []

    print(f"Syncing range: {start_date} to {end_date}")

    for i in range(delta):
        day = start_date + datetime.timedelta(days=i)
        date_str = day.strftime("%Y-%m-%d")
        day_serial = (day - datetime.date(1899, 12, 30)).days
        
        print(f"Fetching {date_str} (serial {day_serial})...", end="", flush=True)
        row_data, tokens = get_fitbit_data(date_str, tokens)
        
        if row_data:
            # Check by serial
            if day_serial in existing_dates_map:
                row_idx = existing_dates_map[day_serial]
                
                # Define the range for all Columns A through M
                range_to_update = f"{TARGET_SHEET_NAME}!A{row_idx}:M{row_idx}"
                
                service.spreadsheets().values().update(
                    spreadsheetId=SPREADSHEET_ID, range=range_to_update,
                    valueInputOption="USER_ENTERED", body={'values': [row_data]}).execute()
                print(" Updated All Mins.")
            else:
                # Append later
                rows_to_append.append(row_data)
                print(" Queued.")
            
            time.sleep(1.2) 
        else:
            print(" Failed.")

    if rows_to_append:
        print(f"Appending {len(rows_to_append)} rows...")
        service.spreadsheets().values().append(
            spreadsheetId=SPREADSHEET_ID, range=f"{TARGET_SHEET_NAME}!A1",
            valueInputOption="USER_ENTERED", body={'values': rows_to_append}).execute()
        print("Sync complete.")
    else:
        print("No new rows to append.")

if __name__ == "__main__":
    sync()
