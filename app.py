import os
import sqlite3
from flask import Flask, render_template, request, redirect, url_for, session, g, abort

app = Flask(__name__)
app.config["APP_NAME"] = "Fantasy"
app.secret_key = os.environ.get("SECRET_KEY", "dev-secret-change-me")

DB_PATH = os.path.join(os.path.dirname(__file__), "app.db")


# -----------------------------
# DB helpers
# -----------------------------
def get_db() -> sqlite3.Connection:
    if "db" not in g:
        g.db = sqlite3.connect(DB_PATH)
        g.db.row_factory = sqlite3.Row
        g.db.execute("PRAGMA foreign_keys = ON;")
    return g.db


@app.teardown_appcontext
def close_db(_exc):
    db = g.pop("db", None)
    if db is not None:
        db.close()


def init_db():
    db = sqlite3.connect(DB_PATH)
    db.execute("PRAGMA foreign_keys = ON;")

    # Users (med admin-flagga)
    db.execute(
        """
        CREATE TABLE IF NOT EXISTS users (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            username TEXT NOT NULL UNIQUE,
            is_admin INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL DEFAULT (datetime('now'))
        );
        """
    )

    # För befintliga DB: försök lägga till is_admin om den saknas
    try:
        db.execute("ALTER TABLE users ADD COLUMN is_admin INTEGER NOT NULL DEFAULT 0;")
    except sqlite3.OperationalError:
        # kolumnen finns redan eller DB är ny
        pass

    # Rounds
    db.execute(
        """
        CREATE TABLE IF NOT EXISTS rounds (
            id INTEGER PRIMARY KEY,
            name TEXT NOT NULL
        );
        """
    )

    # Matches
    db.execute(
        """
        CREATE TABLE IF NOT EXISTS matches (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            round_id INTEGER NOT NULL,
            home_team TEXT NOT NULL,
            away_team TEXT NOT NULL,
            kickoff_at TEXT,
            FOREIGN KEY (round_id) REFERENCES rounds(id) ON DELETE CASCADE
        );
        """
    )

    # Picks (user tips per match)
    db.execute(
        """
        CREATE TABLE IF NOT EXISTS picks (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            match_id INTEGER NOT NULL,
            home_goals INTEGER NOT NULL,
            away_goals INTEGER NOT NULL,
            created_at TEXT NOT NULL DEFAULT (datetime('now')),
            UNIQUE(user_id, match_id),
            FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE,
            FOREIGN KEY (match_id) REFERENCES matches(id) ON DELETE CASCADE
        );
        """
    )

    # Actual results per match
    db.execute(
        """
        CREATE TABLE IF NOT EXISTS results (
            match_id INTEGER PRIMARY KEY,
            home_goals INTEGER NOT NULL,
            away_goals INTEGER NOT NULL,
            FOREIGN KEY (match_id) REFERENCES matches(id) ON DELETE CASCADE
        );
        """
    )

    # Seed: Round 1 (om den saknas)
    db.execute("INSERT OR IGNORE INTO rounds (id, name) VALUES (1, 'Omgång 1');")

    # Seed matches round 1 only if none exist
    existing = db.execute("SELECT COUNT(*) FROM matches WHERE round_id = 1;").fetchone()[0]
    if existing == 0:
        seed_matches = [
            ("AIK", "Hammarby"),
            ("Malmö FF", "IFK Göteborg"),
            ("Djurgården", "IF Elfsborg"),
            ("BK Häcken", "IFK Norrköping"),
            ("IK Sirius", "Brommapojkarna"),
            ("GAIS", "Kalmar FF"),
            ("Mjällby AIF", "Halmstads BK"),
            ("IFK Värnamo", "Västerås SK"),
        ]
        db.executemany(
            "INSERT INTO matches (round_id, home_team, away_team, kickoff_at) VALUES (1, ?, ?, NULL);",
            seed_matches,
        )

    db.commit()
    db.close()


# -----------------------------
# App helpers
# -----------------------------
def current_user():
    return session.get("username")


def require_login():
    if not current_user():
        return redirect(url_for("login"))
    return None


def parse_int(value: str, default: int = 0) -> int:
    try:
        return int(value)
    except Exception:
        return default


def get_user_row(username: str):
    db = get_db()
    return db.execute(
        "SELECT id, username, is_admin FROM users WHERE lower(username)=lower(?)",
        (username,),
    ).fetchone()


def get_user_id(username: str) -> int:
    row = get_user_row(username)
    if not row:
        raise ValueError("User not found")
    return int(row["id"])


def is_admin_user() -> bool:
    u = current_user()
    if not u:
        return False
    row = get_user_row(u)
    return bool(row and row["is_admin"] == 1)


def require_admin():
    guard = require_login()
    if guard:
        return guard
    if not is_admin_user():
        abort(403)
    return None


def calculate_points(tip_h, tip_a, res_h, res_a) -> int:
    # Exakt resultat
    if tip_h == res_h and tip_a == res_a:
        return 10

    points = 0

    # Rätt mål för ett lag
    if tip_h == res_h or tip_a == res_a:
        points = max(points, 5)

    # Rätt vinnare eller oavgjort
    def outcome(h, a):
        if h > a:
            return "H"
        if h < a:
            return "A"
        return "D"

    if outcome(tip_h, tip_a) == outcome(res_h, res_a):
        points = max(points, 3)

    return points


# -----------------------------
# Routes
# -----------------------------
@app.route("/")
def index():
    return render_template("index.html", username=current_user())


@app.route("/register", methods=["GET", "POST"])
def register():
    if request.method == "POST":
        username = request.form.get("username", "").strip()

        if not username:
            return render_template("register.html", username=current_user(), error="Användarnamn kan inte vara tomt.")

        db = get_db()

        # Första användaren blir admin
        user_count = db.execute("SELECT COUNT(*) FROM users;").fetchone()[0]
        make_admin = 1 if user_count == 0 else 0

        try:
            db.execute("INSERT INTO users (username, is_admin) VALUES (?, ?)", (username, make_admin))
            db.commit()
        except sqlite3.IntegrityError:
            return render_template("register.html", username=current_user(), error="Användarnamnet är redan taget.")

        session["username"] = username
        return redirect(url_for("lobby"))

    return render_template("register.html", username=current_user())


@app.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        username = request.form.get("username", "").strip()

        if not username:
            return render_template("login.html", username=current_user(), error="Ange ett användarnamn.")

        db = get_db()
        row = db.execute(
            "SELECT username FROM users WHERE lower(username)=lower(?)",
            (username,),
        ).fetchone()

        if not row:
            return render_template("login.html", username=current_user(), error="Kontot finns inte. Registrera dig först.")

        session["username"] = row["username"]
        return redirect(url_for("lobby"))

    return render_template("login.html", username=current_user())


@app.route("/logout")
def logout():
    session.clear()
    return redirect(url_for("index"))


@app.route("/lobby")
def lobby():
    guard = require_login()
    if guard:
        return guard

    db = get_db()
    users = db.execute("SELECT username, is_admin, created_at FROM users ORDER BY created_at ASC").fetchall()
    rounds = db.execute("SELECT id, name FROM rounds ORDER BY id ASC").fetchall()

    return render_template(
        "lobby.html",
        username=current_user(),
        is_admin=is_admin_user(),
        users=users,
        rounds=rounds,
    )


# ----- Create rounds (admin) -----
@app.route("/admin/create-round", methods=["POST"])
def admin_create_round():
    guard = require_admin()
    if guard:
        return guard

    round_id = parse_int(request.form.get("round_id", "").strip(), default=0)
    name = request.form.get("name", "").strip()

    if round_id <= 0 or not name:
        return redirect(url_for("lobby"))

    db = get_db()
    db.execute("INSERT OR IGNORE INTO rounds (id, name) VALUES (?, ?);", (round_id, name))
    db.commit()
    return redirect(url_for("lobby"))


# ----- Round picks (dynamic) -----
@app.route("/round/<int:round_id>", methods=["GET", "POST"])
def round_view(round_id: int):
    guard = require_login()
    if guard:
        return guard

    db = get_db()
    round_row = db.execute("SELECT id, name FROM rounds WHERE id = ?;", (round_id,)).fetchone()
    if not round_row:
        abort(404)

    user_id = get_user_id(current_user())

    matches = db.execute(
        "SELECT id, home_team, away_team FROM matches WHERE round_id = ? ORDER BY id ASC",
        (round_id,),
    ).fetchall()

    if request.method == "POST":
        for m in matches:
            mid = m["id"]
            hg = parse_int(request.form.get(f"home_{mid}", "").strip(), default=0)
            ag = parse_int(request.form.get(f"away_{mid}", "").strip(), default=0)
            if hg < 0:
                hg = 0
            if ag < 0:
                ag = 0

            db.execute(
                """
                INSERT INTO picks (user_id, match_id, home_goals, away_goals)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(user_id, match_id) DO UPDATE SET
                    home_goals=excluded.home_goals,
                    away_goals=excluded.away_goals
                """,
                (user_id, mid, hg, ag),
            )

        db.commit()
        return redirect(url_for("my_picks", round_id=round_id))

    existing = db.execute(
        """
        SELECT match_id, home_goals, away_goals
        FROM picks
        WHERE user_id = ? AND match_id IN (
            SELECT id FROM matches WHERE round_id = ?
        )
        """,
        (user_id, round_id),
    ).fetchall()

    existing_map = {row["match_id"]: (row["home_goals"], row["away_goals"]) for row in existing}

    return render_template(
        "round.html",
        username=current_user(),
        is_admin=is_admin_user(),
        round_id=round_id,
        round_name=round_row["name"],
        matches=matches,
        existing=existing_map,
    )


@app.route("/my-picks/<int:round_id>")
def my_picks(round_id: int):
    guard = require_login()
    if guard:
        return guard

    db = get_db()
    round_row = db.execute("SELECT id, name FROM rounds WHERE id = ?;", (round_id,)).fetchone()
    if not round_row:
        abort(404)

    user_id = get_user_id(current_user())

    rows = db.execute(
        """
        SELECT m.home_team, m.away_team, p.home_goals, p.away_goals
        FROM picks p
        JOIN matches m ON m.id = p.match_id
        WHERE p.user_id = ? AND m.round_id = ?
        ORDER BY m.id ASC
        """,
        (user_id, round_id),
    ).fetchall()

    return render_template(
        "my_picks.html",
        username=current_user(),
        is_admin=is_admin_user(),
        round_id=round_id,
        round_name=round_row["name"],
        rows=rows,
    )


# ----- Admin: enter results (dynamic) -----
@app.route("/admin/results/<int:round_id>", methods=["GET", "POST"])
def admin_results(round_id: int):
    guard = require_admin()
    if guard:
        return guard

    db = get_db()
    round_row = db.execute("SELECT id, name FROM rounds WHERE id = ?;", (round_id,)).fetchone()
    if not round_row:
        abort(404)

    matches = db.execute(
        "SELECT id, home_team, away_team FROM matches WHERE round_id = ? ORDER BY id ASC",
        (round_id,),
    ).fetchall()

    existing_rows = db.execute(
        """
        SELECT r.match_id, r.home_goals, r.away_goals
        FROM results r
        JOIN matches m ON m.id = r.match_id
        WHERE m.round_id = ?
        """,
        (round_id,),
    ).fetchall()

    existing = {r["match_id"]: (r["home_goals"], r["away_goals"]) for r in existing_rows}

    if request.method == "POST":
        for m in matches:
            mid = m["id"]
            h = parse_int(request.form.get(f"home_{mid}", "").strip(), default=0)
            a = parse_int(request.form.get(f"away_{mid}", "").strip(), default=0)
            if h < 0:
                h = 0
            if a < 0:
                a = 0

            db.execute(
                """
                INSERT INTO results (match_id, home_goals, away_goals)
                VALUES (?, ?, ?)
                ON CONFLICT(match_id) DO UPDATE SET
                    home_goals=excluded.home_goals,
                    away_goals=excluded.away_goals
                """,
                (mid, h, a),
            )

        db.commit()
        return redirect(url_for("leaderboard", round_id=round_id))

    return render_template(
        "admin_results.html",
        username=current_user(),
        is_admin=True,
        round_id=round_id,
        round_name=round_row["name"],
        matches=matches,
        existing=existing,
    )


# ----- Leaderboard per round (dynamic) -----
@app.route("/leaderboard/<int:round_id>")
def leaderboard(round_id: int):
    db = get_db()

    round_row = db.execute("SELECT id, name FROM rounds WHERE id = ?;", (round_id,)).fetchone()
    if not round_row:
        abort(404)

    results = db.execute(
        """
        SELECT m.id AS match_id, r.home_goals AS res_h, r.away_goals AS res_a
        FROM matches m
        JOIN results r ON r.match_id = m.id
        WHERE m.round_id = ?
        """,
        (round_id,),
    ).fetchall()

    if not results:
        return render_template(
            "leaderboard.html",
            username=current_user(),
            is_admin=is_admin_user(),
            round_id=round_id,
            round_name=round_row["name"],
            rows=[],
        )

    results_map = {row["match_id"]: (row["res_h"], row["res_a"]) for row in results}

    picks = db.execute(
        """
        SELECT u.username, p.match_id, p.home_goals AS tip_h, p.away_goals AS tip_a
        FROM picks p
        JOIN users u ON u.id = p.user_id
        JOIN matches m ON m.id = p.match_id
        WHERE m.round_id = ?
        """,
        (round_id,),
    ).fetchall()

    totals = {}
    for p in picks:
        mid = p["match_id"]
        if mid not in results_map:
            continue
        res_h, res_a = results_map[mid]
        pts = calculate_points(p["tip_h"], p["tip_a"], res_h, res_a)
        totals[p["username"]] = totals.get(p["username"], 0) + pts

    rows = [{"username": name, "points": pts} for name, pts in totals.items()]
    rows.sort(key=lambda x: x["points"], reverse=True)

    return render_template(
        "leaderboard.html",
        username=current_user(),
        is_admin=is_admin_user(),
        round_id=round_id,
        round_name=round_row["name"],
        rows=rows,
    )


# ----- Total leaderboard -----
@app.route("/leaderboard/total")
def leaderboard_total():
    db = get_db()

    # Alla resultat (match_id -> (res_h, res_a))
    results = db.execute(
        """
        SELECT r.match_id, r.home_goals AS res_h, r.away_goals AS res_a
        FROM results r
        """
    ).fetchall()

    if not results:
        return render_template(
            "leaderboard_total.html",
            username=current_user(),
            is_admin=is_admin_user(),
            rows=[],
        )

    results_map = {row["match_id"]: (row["res_h"], row["res_a"]) for row in results}

    picks = db.execute(
        """
        SELECT u.username, p.match_id, p.home_goals AS tip_h, p.away_goals AS tip_a
        FROM picks p
        JOIN users u ON u.id = p.user_id
        """
    ).fetchall()

    totals = {}
    for p in picks:
        mid = p["match_id"]
        if mid not in results_map:
            continue
        res_h, res_a = results_map[mid]
        pts = calculate_points(p["tip_h"], p["tip_a"], res_h, res_a)
        totals[p["username"]] = totals.get(p["username"], 0) + pts

    rows = [{"username": name, "points": pts} for name, pts in totals.items()]
    rows.sort(key=lambda x: x["points"], reverse=True)

    return render_template(
        "leaderboard_total.html",
        username=current_user(),
        is_admin=is_admin_user(),
        rows=rows,
    )


@app.errorhandler(403)
def forbidden(_e):
    return render_template("403.html", username=current_user(), is_admin=is_admin_user()), 403


if __name__ == "__main__":
    init_db()
    app.run(debug=True)
