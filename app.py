import os
import uuid
from datetime import datetime
from functools import wraps
from flask import (Flask, render_template, request, redirect, url_for,
                   session, jsonify, flash, send_from_directory)
from werkzeug.security import generate_password_hash, check_password_hash
from werkzeug.exceptions import RequestEntityTooLarge
from database import db, User, Video, Comment, Like, Subscription, View

app = Flask(__name__)
app.secret_key = os.environ.get('SECRET_KEY', 'vt-dev-fallback-do-not-use-in-prod-2026')

# ─── Config ───────────────────────────────────────────────────────────────────
BASE_DIR      = os.path.dirname(os.path.abspath(__file__))
UPLOAD_FOLDER = os.path.join(BASE_DIR, 'static', 'uploads')
ALLOWED_VIDEO = {'mp4', 'webm', 'ogg', 'mov', 'avi'}
ALLOWED_IMAGE = {'jpg', 'jpeg', 'png', 'gif', 'webp'}
MAX_VIDEO_MB  = 200

DATABASE_URL = os.environ.get('DATABASE_URL',
                              f'sqlite:///{os.path.join(BASE_DIR, "viewtube.db")}')
# Render uses postgres:// but SQLAlchemy needs postgresql://
if DATABASE_URL.startswith('postgres://'):
    DATABASE_URL = DATABASE_URL.replace('postgres://', 'postgresql://', 1)

app.config['SQLALCHEMY_DATABASE_URI']        = DATABASE_URL
app.config['SQLALCHEMY_TRACK_MODIFICATIONS'] = False
app.config['MAX_CONTENT_LENGTH']             = MAX_VIDEO_MB * 1024 * 1024

os.makedirs(UPLOAD_FOLDER, exist_ok=True)
db.init_app(app)

CATEGORIES = ['All', 'Gaming', 'Music', 'Tech', 'Science',
              'Cooking', 'Travel', 'Vlogs', 'Film', 'Comedy',
              'Sports', 'Education', 'General']

# ─── Helpers ──────────────────────────────────────────────────────────────────
def allowed_video(filename):
    return '.' in filename and filename.rsplit('.', 1)[1].lower() in ALLOWED_VIDEO

def allowed_image(filename):
    return '.' in filename and filename.rsplit('.', 1)[1].lower() in ALLOWED_IMAGE

def login_required(f):
    @wraps(f)
    def decorated(*args, **kwargs):
        if 'user_id' not in session:
            flash('Please log in first.', 'warning')
            return redirect(url_for('login'))
        return f(*args, **kwargs)
    return decorated

def current_user():
    if 'user_id' in session:
        return db.session.get(User, session['user_id'])
    return None

def format_count(n):
    n = n or 0
    if n >= 1_000_000: return f'{n / 1_000_000:.1f}M'
    if n >= 1_000:     return f'{n / 1_000:.1f}K'
    return str(n)

def time_ago(dt):
    if not dt:
        return ''
    diff = datetime.utcnow() - dt
    s    = diff.total_seconds()
    if s < 60:        return 'just now'
    if s < 3_600:     return f'{int(s // 60)}m ago'
    if s < 86_400:    return f'{int(s // 3_600)}h ago'
    if s < 604_800:   return f'{int(s // 86_400)}d ago'
    if s < 2_592_000: return f'{int(s // 604_800)}w ago'
    if s < 31_536_000:return f'{int(s // 2_592_000)}mo ago'
    return f'{int(s // 31_536_000)}y ago'

app.jinja_env.filters['format_count'] = format_count
app.jinja_env.filters['time_ago']     = time_ago

# ─── Error handlers ───────────────────────────────────────────────────────────
@app.errorhandler(404)
def not_found(e):
    return render_template('error.html', code=404,
                           message='Page not found.',
                           user=current_user()), 404

@app.errorhandler(413)
@app.errorhandler(RequestEntityTooLarge)
def file_too_large(e):
    flash(f'File too large. Maximum size is {MAX_VIDEO_MB} MB.', 'error')
    return redirect(url_for('upload'))

@app.errorhandler(500)
def server_error(e):
    return render_template('error.html', code=500,
                           message='Something went wrong. Please try again.',
                           user=current_user()), 500

# ─── Pages ────────────────────────────────────────────────────────────────────
@app.route('/')
def index():
    q        = request.args.get('q', '').strip()
    category = request.args.get('cat', '')
    query    = Video.query.filter_by(is_public=True)
    if q:
        query = query.filter(
            (Video.title.ilike(f'%{q}%')) |
            (Video.description.ilike(f'%{q}%'))
        )
    if category and category != 'All':
        query = query.filter_by(category=category)
    videos = query.order_by(Video.created_at.desc()).limit(40).all()
    return render_template('index.html',
                           videos=videos,
                           categories=CATEGORIES,
                           selected_cat=category,
                           q=q,
                           user=current_user())

@app.route('/watch/<video_id>')
def watch(video_id):
    video = Video.query.filter_by(id=video_id).first_or_404()
    user  = current_user()

    # Track view once per IP
    ip = request.headers.get('X-Forwarded-For', request.remote_addr)
    ip = ip.split(',')[0].strip()
    if not View.query.filter_by(video_id=video_id, ip=ip).first():
        db.session.add(View(video_id=video_id, ip=ip))
        video.view_count = (video.view_count or 0) + 1
        db.session.commit()

    comments   = (Comment.query
                  .filter_by(video_id=video_id)
                  .order_by(Comment.created_at.desc())
                  .all())
    liked      = False
    subscribed = False
    if user:
        liked      = Like.query.filter_by(
                         user_id=user.id, video_id=video_id).first() is not None
        subscribed = Subscription.query.filter_by(
                         subscriber_id=user.id,
                         channel_id=video.user_id).first() is not None

    related = (Video.query
               .filter(Video.id != video_id, Video.is_public == True)
               .order_by(Video.view_count.desc())
               .limit(12).all())

    return render_template('watch.html',
                           video=video,
                           comments=comments,
                           liked=liked,
                           subscribed=subscribed,
                           related=related,
                           user=user)

@app.route('/upload', methods=['GET', 'POST'])
@login_required
def upload():
    user = current_user()
    if request.method == 'POST':
        title       = request.form.get('title', '').strip()
        description = request.form.get('description', '').strip()
        category    = request.form.get('category', 'General')
        is_public   = request.form.get('visibility', 'public') != 'private'
        video_file  = request.files.get('video')
        thumb_file  = request.files.get('thumbnail')

        if not title:
            flash('Please add a title for your video.', 'error')
            return render_template('upload.html', user=user, categories=CATEGORIES[1:])
        if not video_file or not video_file.filename:
            flash('Please select a video file.', 'error')
            return render_template('upload.html', user=user, categories=CATEGORIES[1:])
        if not allowed_video(video_file.filename):
            flash('Invalid format. Allowed: MP4, WebM, MOV, OGG, AVI.', 'error')
            return render_template('upload.html', user=user, categories=CATEGORIES[1:])

        vid_ext  = video_file.filename.rsplit('.', 1)[1].lower()
        vid_name = f"{uuid.uuid4().hex}.{vid_ext}"
        try:
            video_file.save(os.path.join(UPLOAD_FOLDER, vid_name))
        except Exception:
            flash('Upload failed. Please try again.', 'error')
            return render_template('upload.html', user=user, categories=CATEGORIES[1:])

        thumb_name = None
        if thumb_file and thumb_file.filename and allowed_image(thumb_file.filename):
            t_ext      = thumb_file.filename.rsplit('.', 1)[1].lower()
            thumb_name = f"thumb_{uuid.uuid4().hex}.{t_ext}"
            try:
                thumb_file.save(os.path.join(UPLOAD_FOLDER, thumb_name))
            except Exception:
                thumb_name = None

        video_id = uuid.uuid4().hex[:10]
        v = Video(id=video_id, title=title, description=description,
                  category=category, is_public=is_public,
                  filename=vid_name, thumbnail=thumb_name,
                  user_id=user.id)
        db.session.add(v)
        db.session.commit()
        flash('Video uploaded! 🎉', 'success')
        return redirect(url_for('watch', video_id=video_id))

    return render_template('upload.html', user=user, categories=CATEGORIES[1:])

@app.route('/channel/<int:user_id>')
def channel(user_id):
    owner = db.session.get(User, user_id)
    if not owner:
        return render_template('error.html', code=404,
                               message='Channel not found.',
                               user=current_user()), 404
    user   = current_user()
    videos = (Video.query
              .filter_by(user_id=user_id, is_public=True)
              .order_by(Video.created_at.desc())
              .all())
    subscribed = False
    if user:
        subscribed = Subscription.query.filter_by(
                         subscriber_id=user.id,
                         channel_id=user_id).first() is not None
    sub_count = Subscription.query.filter_by(channel_id=user_id).count()
    return render_template('channel.html',
                           owner=owner, videos=videos,
                           subscribed=subscribed, sub_count=sub_count,
                           user=user)

# ─── Auth ─────────────────────────────────────────────────────────────────────
@app.route('/signup', methods=['GET', 'POST'])
def signup():
    if 'user_id' in session:
        return redirect(url_for('index'))
    if request.method == 'POST':
        username = request.form.get('username', '').strip()
        email    = request.form.get('email', '').strip().lower()
        password = request.form.get('password', '')

        if not username or not email or not password:
            flash('All fields are required.', 'error')
            return render_template('signup.html')
        if len(username) < 3:
            flash('Username must be at least 3 characters.', 'error')
            return render_template('signup.html')
        if len(password) < 6:
            flash('Password must be at least 6 characters.', 'error')
            return render_template('signup.html')
        if User.query.filter_by(username=username).first():
            flash('That username is already taken.', 'error')
            return render_template('signup.html')
        if User.query.filter_by(email=email).first():
            flash('That email is already registered.', 'error')
            return render_template('signup.html')

        user = User(username=username, email=email,
                    password=generate_password_hash(password))
        db.session.add(user)
        db.session.commit()
        session['user_id'] = user.id
        flash(f'Welcome to ViewTube, {username}! 🎬', 'success')
        return redirect(url_for('index'))
    return render_template('signup.html')

@app.route('/login', methods=['GET', 'POST'])
def login():
    if 'user_id' in session:
        return redirect(url_for('index'))
    if request.method == 'POST':
        identifier = request.form.get('identifier', '').strip()
        password   = request.form.get('password', '')
        if not identifier or not password:
            flash('Please fill in all fields.', 'error')
            return render_template('login.html')
        user = User.query.filter(
            (User.email == identifier.lower()) | (User.username == identifier)
        ).first()
        if user and check_password_hash(user.password, password):
            session['user_id'] = user.id
            flash(f'Welcome back, {user.username}! 👋', 'success')
            next_page = request.args.get('next', '')
            return redirect(next_page if next_page.startswith('/') else url_for('index'))
        flash('Incorrect username or password.', 'error')
    return render_template('login.html')

@app.route('/logout')
def logout():
    session.clear()
    flash('You have been logged out.', 'success')
    return redirect(url_for('index'))

# ─── JSON API ─────────────────────────────────────────────────────────────────
@app.route('/api/like/<video_id>', methods=['POST'])
@login_required
def toggle_like(video_id):
    user  = current_user()
    video = Video.query.filter_by(id=video_id).first_or_404()
    existing = Like.query.filter_by(user_id=user.id, video_id=video_id).first()
    if existing:
        db.session.delete(existing)
        video.like_count = max(0, (video.like_count or 1) - 1)
        liked = False
    else:
        db.session.add(Like(user_id=user.id, video_id=video_id))
        video.like_count = (video.like_count or 0) + 1
        liked = True
    db.session.commit()
    return jsonify({'liked': liked, 'count': format_count(video.like_count)})

@app.route('/api/subscribe/<int:channel_id>', methods=['POST'])
@login_required
def toggle_subscribe(channel_id):
    user  = current_user()
    owner = db.session.get(User, channel_id)
    if not owner:
        return jsonify({'error': 'Channel not found'}), 404
    if user.id == channel_id:
        return jsonify({'error': 'Cannot subscribe to yourself'}), 400
    existing = Subscription.query.filter_by(
                   subscriber_id=user.id, channel_id=channel_id).first()
    if existing:
        db.session.delete(existing)
        owner.subscriber_count = max(0, (owner.subscriber_count or 1) - 1)
        subscribed = False
    else:
        db.session.add(Subscription(subscriber_id=user.id, channel_id=channel_id))
        owner.subscriber_count = (owner.subscriber_count or 0) + 1
        subscribed = True
    db.session.commit()
    return jsonify({'subscribed': subscribed,
                    'count': format_count(owner.subscriber_count)})

@app.route('/api/comment/<video_id>', methods=['POST'])
@login_required
def add_comment(video_id):
    user  = current_user()
    Video.query.filter_by(id=video_id).first_or_404()
    data  = request.get_json(silent=True) or {}
    text  = str(data.get('text', '')).strip()
    if not text:
        return jsonify({'error': 'Comment cannot be empty'}), 400
    if len(text) > 2000:
        return jsonify({'error': 'Comment too long (max 2000 chars)'}), 400
    comment = Comment(text=text, user_id=user.id, video_id=video_id)
    db.session.add(comment)
    db.session.commit()
    return jsonify({
        'id':       comment.id,
        'text':     comment.text,
        'username': user.username,
        'avatar':   user.username[0].upper(),
        'time':     'just now'
    })

@app.route('/api/delete_comment/<int:comment_id>', methods=['DELETE'])
@login_required
def delete_comment(comment_id):
    user    = current_user()
    comment = db.session.get(Comment, comment_id)
    if not comment:
        return jsonify({'error': 'Comment not found'}), 404
    if comment.user_id != user.id:
        return jsonify({'error': 'Unauthorized'}), 403
    db.session.delete(comment)
    db.session.commit()
    return jsonify({'deleted': True})

@app.route('/uploads/<filename>')
def uploaded_file(filename):
    return send_from_directory(UPLOAD_FOLDER, filename)

# ─── Startup ──────────────────────────────────────────────────────────────────
with app.app_context():
    db.create_all()

if __name__ == '__main__':
    port  = int(os.environ.get('PORT', 5000))
    debug = os.environ.get('FLASK_DEBUG', 'false').lower() == 'true'
    app.run(host='0.0.0.0', port=port, debug=debug)
