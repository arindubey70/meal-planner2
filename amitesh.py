from dotenv import load_dotenv
from pathlib import Path
load_dotenv(Path(__file__).parent / ".env")
import os
import json
import time
from functools import wraps
from threading import Timer
import webbrowser
import requests
import openai
from flask import Flask, request, render_template_string, redirect, url_for, session, flash
from werkzeug.security import generate_password_hash, check_password_hash

app = Flask(__name__)
FATSECRET_CLIENT_ID = os.environ.get("FATSECRET_CLIENT_ID", "9cb91d4bb04d4cdfac73957f9c21009e").strip()
FATSECRET_CLIENT_SECRET = os.environ.get("FATSECRET_CLIENT_SECRET", "11902e72c21a40299849a882d1148bdc").strip()
app.secret_key = os.environ.get("FLASK_SECRET_KEY", "super-secret-dev-key")
OPENAI_API_KEY = os.environ.get("OPENAI_API_KEY", "")
if OPENAI_API_KEY:
    openai.api_key = OPENAI_API_KEY
USERS_FILE = "users.json"
_token_cache = {"access_token": None, "expires_at": 0}

def open_browser():
    try:
        webbrowser.open_new("http://127.0.0.1:5000/")
    except Exception:
        pass

def start_server():
    Timer(1, open_browser).start()
    app.run(debug=True)

def get_fatsecret_access_token():
    now = int(time.time())
    if _token_cache["access_token"] and _token_cache["expires_at"] - 10 > now:
        return _token_cache["access_token"]
    token_url = "https://oauth.fatsecret.com/connect/token"
    auth = (FATSECRET_CLIENT_ID, FATSECRET_CLIENT_SECRET)
    headers = {"Content-Type": "application/x-www-form-urlencoded"}
    data = {"grant_type": "client_credentials", "scope": "basic"}
    try:
        resp = requests.post(token_url, headers=headers, data=data, auth=auth, timeout=10)
        resp.raise_for_status()
        token_data = resp.json()
        access_token = token_data.get("access_token")
        expires_in = int(token_data.get("expires_in", 3600))
        if not access_token:
            app.logger.error("FatSecret token response missing access_token: %s", token_data)
            return None
        _token_cache["access_token"] = access_token
        _token_cache["expires_at"] = now + expires_in
        return access_token
    except Exception as e:
        app.logger.error("Error fetching FatSecret token: %s", e)
        return None

def safe_float(val):
    try:
        return float(val)
    except Exception:
        return "N/A"

def get_nutrition_info(meal):
    access_token = get_fatsecret_access_token()
    if not access_token:
        return {"name": meal, "calories": "N/A", "protein": "N/A", "fat": "N/A", "carbs": "N/A"}
    headers = {"Authorization": f"Bearer {access_token}"}
    search_url = "https://platform.fatsecret.com/rest/server.api"
    try:
        search_params = {
            "method": "foods.search",
            "search_expression": meal,
            "format": "json"
        }
        search_resp = requests.get(search_url, headers=headers, params=search_params, timeout=10)
        search_resp.raise_for_status()
        search_json = search_resp.json()
        foods = search_json.get("foods", {}).get("food", [])
        if not foods:
            return {"name": meal, "calories": "N/A", "protein": "N/A", "fat": "N/A", "carbs": "N/A"}
        first_food = foods[0]
        food_id = first_food.get("food_id")
        food_name = first_food.get("food_name", meal)
        detail_params = {"method": "food.get", "food_id": food_id, "format": "json"}
        detail_resp = requests.get(search_url, headers=headers, params=detail_params, timeout=10)
        detail_resp.raise_for_status()
        detail_json = detail_resp.json()
        servings = detail_json.get("food", {}).get("servings", {}).get("serving", {})
        if not servings:
            return {"name": food_name, "calories": "N/A", "protein": "N/A", "fat": "N/A", "carbs": "N/A"}
        serving = servings[0] if isinstance(servings, list) else servings
        calories = safe_float(serving.get("calories", "N/A"))
        protein = safe_float(serving.get("protein", "N/A"))
        fat = safe_float(serving.get("fat", "N/A"))
        carbs = safe_float(serving.get("carbohydrate", "N/A"))
        return {
            "name": food_name,
            "calories": calories,
            "protein": protein,
            "fat": fat,
            "carbs": carbs
        }
    except Exception as e:
        app.logger.error("FatSecret API error for '%s': %s", meal, e)
        return {"name": meal, "calories": "N/A", "protein": "N/A", "fat": "N/A", "carbs": "N/A"}

def load_users():
    if not os.path.exists(USERS_FILE):
        return {}
    try:
        with open(USERS_FILE, "r") as f:
            return json.load(f)
    except Exception:
        return {}

def save_users(users):
    with open(USERS_FILE, "w") as f:
        json.dump(users, f)

def login_required(f):
    @wraps(f)
    def decorated(*args, **kwargs):
        if not session.get("username"):
            return redirect(url_for("login"))
        return f(*args, **kwargs)
    return decorated

def generate_ai_meals(user_info, max_meals=3):
    if not OPENAI_API_KEY:
        return []
    prompt = f"Provide {max_meals} simple meal suggestions (just the meal name) tailored to this user. Age: {user_info.get('age')}, Weight(kg): {user_info.get('weight')}, Height(m): {user_info.get('height')}, Gender: {user_info.get('gender')}, Goal: {user_info.get('goal')}, Diet: {user_info.get('diet')}. Output only the meal names, each on its own line."
    try:
        resp = openai.ChatCompletion.create(model="gpt-3.5-turbo", messages=[{"role":"system","content":"You are a helpful nutrition assistant."},{"role":"user","content":prompt}], temperature=0.7, max_tokens=200)
        text = resp.choices[0].message.content.strip()
        lines = [line.strip(" -•\t") for line in text.splitlines() if line.strip()]
        meals = []
        for line in lines:
            if len(meals) >= max_meals:
                break
            parts = line.split(":")
            candidate = parts[-1].strip() if len(parts) > 1 else line.strip()
            if candidate and candidate.lower() not in [m.lower() for m in meals]:
                meals.append(candidate)
        return meals
    except Exception as e:
        app.logger.error("OpenAI error: %s", e)
        return []

@app.route("/")
def home():
    return render_template_string("""
    <!DOCTYPE html>
    <html lang="en">
    <head>
        <meta charset="UTF-8">
        <meta name="viewport" content="width=device-width, initial-scale=1.0">
        <title>Your Meal Planner</title>
        <style>
            body {
                font-family: 'Segoe UI', Tahoma, Geneva, Verdana, sans-serif;
                background-image: url('/static/home_background.jpg');
                background-size: cover;
                background-position: center;
                display: flex;
                flex-direction: column;
                min-height: 100vh;
                margin: 0;
                color: #333;
                align-items: center;
                padding-top: 60px;
                box-sizing: border-box;
            }
            .container {
                background-color: rgba(255, 255, 255, 0.95);
                padding: 40px;
                border-radius: 15px;
                box-shadow: 0 8px 16px rgba(0, 0, 0, 0.1);
                text-align: center;
                max-width: 600px;
                width: 90%;
            }
            h1 { color: #26a69a; font-size: 2.2em; margin-bottom: 20px; }
            .button {
                display: inline-block;
                padding: 12px 24px;
                margin: 10px;
                text-decoration: none;
                color: white;
                background-color: #26a69a;
                border-radius: 8px;
                font-weight: bold;
            }
            .button:hover { background-color: #00897b; }
        </style>
    </head>
    <body>
        <div class="container">
            <h1>Plan Your Meals Effortlessly</h1>
            <p>Get personalized meal plans tailored to your dietary needs and goals.</p>
            {% if session.username %}
                <p>Signed in as <strong>{{ session.username }}</strong></p>
                <a href="{{ url_for('meal_plan_form') }}" class="button">Generate Meal Plan</a>
                <a href="{{ url_for('logout') }}" class="button">Logout</a>
            {% else %}
                <a href="/signup" class="button">Sign Up</a>
                <a href="/login" class="button">Login</a>
            {% endif %}
        </div>
    </body>
    </html>
    """)

@app.route("/signup", methods=["GET", "POST"])
def signup():
    if request.method == "POST":
        username = request.form["username"].strip()
        password = request.form["password"]
        if not username or not password:
            flash("Username and password required.", "error")
            return redirect(url_for("signup"))
        users = load_users()
        if username in users:
            return render_template_string("""
                <style>body { font-family: sans-serif; text-align: center; padding-top: 50px; background-color: #f4f4f4; }</style>
                <p>Username already exists. <a href="/login" style="color: #26a69a; text-decoration: none;">Try logging in</a>.</p>
            """)
        users[username] = generate_password_hash(password)
        save_users(users)
        session["username"] = username
        return redirect(url_for("meal_plan_form"))
    return render_template_string("""
    <!DOCTYPE html>
    <html lang="en">
    <head>
        <meta charset="UTF-8">
        <meta name="viewport" content="width=device-width, initial-scale=1.0">
        <title>Sign Up</title>
        <style>
            body { font-family: 'Segoe UI', Tahoma, Geneva, Verdana, sans-serif; background-image: url('/static/signup_background.jpg'); background-size: cover; background-position: center; display: flex; justify-content: center; align-items: center; min-height: 100vh; margin: 0; color: #333; box-sizing: border-box; }
            .signup-container { background-color: rgba(255, 255, 255, 0.95); padding: 30px; border-radius: 12px; width: 360px; box-shadow: 0 8px 16px rgba(0,0,0,0.08); }
            h2 { color: #26a69a; margin-bottom: 20px; }
            input { padding: 10px; margin-bottom: 12px; width: 100%; border-radius: 8px; border: 1px solid #ccc; }
            button { padding: 12px; width: 100%; background: #26a69a; color: white; border: none; border-radius: 8px; font-weight: bold; }
        </style>
    </head>
    <body>
        <div class="signup-container">
            <h2>Create Your Account</h2>
            <form method="POST">
                <input type="text" name="username" placeholder="Username" required>
                <input type="password" name="password" placeholder="Password" required>
                <button type="submit">Sign Up</button>
                <p style="margin-top: 12px; font-size: 0.9em;">Already have an account? <a href="/login" style="color: #26a69a;">Log in</a></p>
            </form>
        </div>
    </body>
    </html>
    """)

@app.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        username = request.form["username"].strip()
        password = request.form["password"]
        users = load_users()
        if not users:
            return render_template_string("""
                <style>body { font-family: sans-serif; text-align: center; padding-top: 50px; background-color: #f4f4f4; }</style>
                <p>No users registered yet. <a href="/signup" style="color: #26a69a; text-decoration: none;">Sign up</a> first.</p>
            """)
        user_hash = users.get(username)
        if user_hash and check_password_hash(user_hash, password):
            session["username"] = username
            return redirect(url_for("meal_plan_form"))
        return render_template_string("""
            <style>body { font-family: sans-serif; text-align: center; padding-top: 50px; background-color: #f4f4f4; }</style>
            <p>Invalid credentials. Please try again or <a href="/signup" style="color: #26a69a; text-decoration: none;">sign up</a>.</p>
        """)
    return render_template_string("""
    <!DOCTYPE html>
    <html lang="en">
    <head>
        <meta charset="UTF-8"><meta name="viewport" content="width=device-width, initial-scale=1.0">
        <title>Login</title>
        <style>
            body { font-family: 'Segoe UI', Tahoma, Geneva, Verdana, sans-serif; background-image: url('/static/login_background.jpg'); background-size: cover; background-position: center; display: flex; justify-content: center; align-items: center; min-height: 100vh; margin: 0; color: #333; box-sizing: border-box; }
            .login-container { background-color: rgba(255, 255, 255, 0.95); padding: 30px; border-radius: 12px; width: 360px; box-shadow: 0 8px 16px rgba(0,0,0,0.08); }
            h2 { color: #26a69a; margin-bottom: 20px; }
            input { padding: 10px; margin-bottom: 12px; width: 100%; border-radius: 8px; border: 1px solid #ccc; }
            button { padding: 12px; width: 100%; background: #26a69a; color: white; border: none; border-radius: 8px; font-weight: bold; }
        </style>
    </head>
    <body>
        <div class="login-container">
            <h2>Welcome Back!</h2>
            <form method="POST">
                <input type="text" name="username" placeholder="Username" required>
                <input type="password" name="password" placeholder="Password" required>
                <button type="submit">Login</button>
                <p style="margin-top: 12px; font-size: 0.9em;">Don't have an account? <a href="/signup" style="color: #26a69a;">Sign up</a></p>
            </form>
        </div>
    </body>
    </html>
    """)

@app.route("/logout")
def logout():
    session.pop("username", None)
    return redirect(url_for("home"))

@app.route("/meal_plan_form", methods=["GET", "POST"])
@login_required
def meal_plan_form():
    if request.method == "POST":
        try:
            user = {
                "age": int(request.form["age"]),
                "weight": float(request.form["weight"]),
                "height": float(request.form["height"]),
                "gender": request.form["gender"].lower(),
                "goal": request.form["goal"].lower().replace(" ", "_"),
                "diet": request.form["diet"].lower().replace("-", "_")
            }
        except Exception:
            return "Invalid input. Please make sure numeric fields are numbers.", 400

        meal_plans = {
            "weight_loss": {
                "vegan": ["Oatmeal with berries", "Quinoa salad", "Vegetable stir-fry"],
                "keto": ["Avocado and eggs", "Grilled chicken with spinach", "Salmon with broccoli"],
                "diabetic": ["Greek yogurt with nuts", "Grilled fish with quinoa", "Vegetable soup"],
                "gluten_free": ["Smoothie bowl", "Brown rice with grilled chicken", "Steamed vegetables"]
            },
            "muscle_gain": {
                "vegan": ["Tofu stir-fry", "Vegan burrito bowl", "Lentil soup"],
                "keto": ["Beef steak with avocado", "Chicken breast with asparagus", "Salmon with cauliflower rice"],
                "diabetic": ["Grilled chicken with broccoli", "Greek yogurt with berries", "Tuna salad"],
                "gluten_free": ["Quinoa salad", "Rice with grilled chicken", "Grilled fish with steamed veggies"]
            },
            "healthy_eating": {
                "vegan": ["Chickpea salad", "Vegan quinoa burger", "Avocado toast"],
                "keto": ["Bacon and eggs", "Avocado salad", "Chicken thighs with spinach"],
                "diabetic": ["Cauliflower rice stir-fry", "Baked salmon", "Egg salad"],
                "gluten_free": ["Gluten-free pasta with vegetables", "Grilled chicken with quinoa", "Fruit salad"]
            }
        }

        selected_meals = meal_plans.get(user["goal"], {}).get(user["diet"], ["No meal plan available"])
        ai_suggestions = generate_ai_meals(user, max_meals=3)
        combined_meals = []
        seen = set()
        for m in ai_suggestions + selected_meals:
            key = m.strip().lower()
            if key and key not in seen:
                combined_meals.append(m)
                seen.add(key)
        if not combined_meals:
            combined_meals = selected_meals

        meal_data = [get_nutrition_info(meal) for meal in combined_meals]

        totals = {"calories": 0.0, "protein": 0.0, "fat": 0.0, "carbs": 0.0}
        for m in meal_data:
            for k in ("calories", "protein", "fat", "carbs"):
                v = m.get(k)
                if isinstance(v, (int, float)):
                    totals[k] += float(v)

        def display_val(v):
            return f"{v:.1f}" if isinstance(v, (int, float)) else "N/A"

        return render_template_string("""
        <!DOCTYPE html>
        <html lang="en">
        <head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
            <title>Your Meal Plan</title>
            <style>
                body { font-family: 'Segoe UI', Tahoma, Geneva, Verdana, sans-serif; background-image: url('/static/meal_plan_background.jpg'); background-size: cover; background-position: center; padding: 30px; color: #333; box-sizing: border-box; }
                .container { max-width: 800px; margin: 30px auto; background-color: rgba(255,255,255,0.95); padding: 30px; border-radius: 15px; }
                h2 { color: #26a69a; text-align: center; }
                .meal { background-color: #f9f9f9; padding: 20px; margin-bottom: 15px; border-radius: 8px; border-left: 5px solid #26a69a; }
                .summary { padding: 15px; background: #fff; border: 1px solid #eee; border-radius: 8px; margin-top: 20px; }
            </style>
        </head>
        <body>
            <div class="container">
                <h2>Your Personalized Meal Plan</h2>
                {% if meals %}
                    {% for item in meals %}
                        <div class="meal">
                            <strong>{{ item.name }}</strong>
                            <p>Calories: {{ item.calories if item.calories != 'N/A' else 'N/A' }} kcal</p>
                            <p>Protein: {{ item.protein if item.protein != 'N/A' else 'N/A' }}g | Fat: {{ item.fat if item.fat != 'N/A' else 'N/A' }}g | Carbs: {{ item.carbs if item.carbs != 'N/A' else 'N/A' }}g</p>
                        </div>
                    {% endfor %}
                    <div class="summary">
                        <strong>Daily totals (sum of displayed servings):</strong>
                        <p>Calories: {{ totals.calories_display }} kcal</p>
                        <p>Protein: {{ totals.protein_display }} g | Fat: {{ totals.fat_display }} g | Carbs: {{ totals.carbs_display }} g</p>
                    </div>
                {% else %}
                    <p>No meal plan available for your selection.</p>
                {% endif %}
                <p style="margin-top:20px;"><a href="{{ url_for('home') }}" style="color:#26a69a;">Back to Home</a></p>
            </div>
        </body>
        </html>
        """, meals=meal_data,
           totals={
               "calories_display": display_val(totals["calories"]) if any(isinstance(m.get("calories"), (int, float)) for m in meal_data) else "N/A",
               "protein_display": display_val(totals["protein"]) if any(isinstance(m.get("protein"), (int, float)) for m in meal_data) else "N/A",
               "fat_display": display_val(totals["fat"]) if any(isinstance(m.get("fat"), (int, float)) for m in meal_data) else "N/A",
               "carbs_display": display_val(totals["carbs"]) if any(isinstance(m.get("carbs"), (int, float)) for m in meal_data) else "N/A"
           })

    return render_template_string("""
    <!DOCTYPE html>
    <html lang="en">
    <head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
        <title>Meal Plan Preferences</title>
        <style>
            body { font-family: 'Segoe UI', Tahoma, Geneva, Verdana, sans-serif; background: linear-gradient(135deg, #e0f7fa 0%, #b2ebf2 100%); display:flex; flex-direction:column; align-items:center; padding:50px 20px; box-sizing:border-box; }
            form { background: white; padding: 30px; border-radius: 15px; box-shadow: 0 8px 16px rgba(0,0,0,0.1); border: 2px solid #26a69a; width: 100%; max-width: 400px; }
            label { display:block; margin-bottom:8px; color:#555; font-weight:bold; }
            input[type="number"], select { padding:12px; margin-bottom:20px; width: calc(100% - 24px); border-radius:8px; border:1px solid #ccc; }
            input[type="submit"] { background-color:#26a69a; color:white; padding:12px 20px; border:none; border-radius:10px; cursor:pointer; font-weight:bold; width:100%; }
        </style>
    </head>
    <body>
        <h2>🍎 Tell Us About Your Meal Plan</h2>
        <form method="POST">
            <label for="age">Age:</label>
            <input type="number" id="age" name="age" required>
            <label for="weight">Weight (kg):</label>
            <input type="number" id="weight" name="weight" required>
            <label for="height">Height (m):</label>
            <input type="number" id="height" name="height" step="0.01" required>
            <label for="gender">Gender:</label>
            <select id="gender" name="gender">
                <option>Male</option><option>Female</option><option>Other</option>
            </select>
            <label for="goal">Goal:</label>
            <select id="goal" name="goal">
                <option>Weight Loss</option><option>Muscle Gain</option><option>Healthy Eating</option>
            </select>
            <label for="diet">Diet Type:</label>
            <select id="diet" name="diet">
                <option>Vegan</option><option>Keto</option><option>Diabetic</option><option>Gluten-Free</option>
            </select>
            <input type="submit" value="Generate Meal Plan">
        </form>
    </body>
    </html>
    """)

if __name__ == "__main__":
    start_server()
