from flask import Blueprint, request, jsonify, send_file, send_from_directory, current_app
from models.user import User, db
from models.file import File
from utils.storage import allowed_file, get_mime_type, generate_unique_filename, create_user_upload_dir
import os
from datetime import datetime
from werkzeug.utils import secure_filename
import secrets

files_bp = Blueprint('files', __name__)

# =====================================================
# UPLOAD FILE
# =====================================================
@files_bp.route('/api/files/upload', methods=['POST'])
def upload_file():
    """Upload a file"""

    try:
        # 1️⃣ Validate file presence
        if 'file' not in request.files:
            return jsonify({'error': 'No file provided'}), 400

        file = request.files['file']

        if file.filename == '':
            return jsonify({'error': 'No file selected'}), 400

        # 2️⃣ Validate user_id (multipart/form-data → request.form)
        user_id = request.form.get('user_id')
        if not user_id:
            return jsonify({'error': 'User ID is required'}), 400

        user = User.query.get(user_id)
        if not user:
            return jsonify({'error': 'User not found'}), 404

        # 3️⃣ Optional parent folder
        parent_id = request.form.get('parent_id')
        if parent_id:
            parent = File.query.filter_by(
                id=parent_id,
                user_id=user_id,
                is_folder=True,
                is_trashed=False
            ).first()
            if not parent:
                return jsonify({'error': 'Parent folder not found'}), 404
        else:
            parent_id = None

        # 4️⃣ Validate file type
        if not allowed_file(file.filename):
            return jsonify({'error': 'File type not allowed'}), 400

        # 5️⃣ Check file size
        file.seek(0, os.SEEK_END)
        file_size = file.tell()
        file.seek(0)

        if not user.has_storage_space(file_size):
            return jsonify({'error': 'Insufficient storage space'}), 400

        # 6️⃣ Prepare storage
        original_filename = secure_filename(file.filename)
        unique_filename = generate_unique_filename(original_filename, user_id)
        user_dir = create_user_upload_dir(user_id)
        filepath = os.path.join(user_dir, unique_filename)

        # 7️⃣ Save file
        file.save(filepath)

        # 8️⃣ Get MIME type
        mime_type = get_mime_type(filepath)

        # 9️⃣ Create database record
        new_file = File(
            filename=unique_filename,
            original_filename=original_filename,
            filepath=filepath,
            size=file_size,
            mime_type=mime_type,
            user_id=user_id,
            parent_id=parent_id,
            is_folder=False
        )

        db.session.add(new_file)
        user.update_storage_used()
        db.session.commit()

        return jsonify({
            'message': 'File uploaded successfully',
            'file': new_file.to_dict()
        }), 201

    except Exception as e:
        db.session.rollback()
        if 'filepath' in locals() and os.path.exists(filepath):
            os.remove(filepath)
        current_app.logger.error(str(e))
        return jsonify({'error': 'Upload failed'}), 500


# =====================================================
# CREATE FOLDER
# =====================================================
@files_bp.route('/api/files/create-folder', methods=['POST'])
def create_folder():
    data = request.get_json() or {}

    if 'user_id' not in data or 'name' not in data:
        return jsonify({'error': 'User ID and folder name are required'}), 400

    user_id = data['user_id']
    folder_name = data['name'].strip()
    parent_id = data.get('parent_id')

    if not folder_name:
        return jsonify({'error': 'Folder name cannot be empty'}), 400

    user = User.query.get(user_id)
    if not user:
        return jsonify({'error': 'User not found'}), 404

    if parent_id:
        parent = File.query.filter_by(
            id=parent_id,
            user_id=user_id,
            is_folder=True
        ).first()
        if not parent:
            return jsonify({'error': 'Parent folder not found'}), 404

    existing = File.query.filter_by(
        original_filename=folder_name,
        parent_id=parent_id,
        user_id=user_id,
        is_folder=True,
        is_trashed=False
    ).first()

    if existing:
        return jsonify({'error': 'A folder with this name already exists'}), 409

    folder = File(
        filename=folder_name,
        original_filename=folder_name,
        filepath='',
        size=0,
        is_folder=True,
        user_id=user_id,
        parent_id=parent_id,
        mime_type='inode/directory'
    )

    db.session.add(folder)
    db.session.commit()

    return jsonify({
        'message': 'Folder created successfully',
        'folder': folder.to_dict()
    }), 201


# =====================================================
# LIST FILES
# =====================================================
@files_bp.route('/api/files/list', methods=['GET'])
def list_files():
    user_id = request.args.get('user_id')
    parent_id = request.args.get('parent_id')
    show_trashed = request.args.get('trashed', 'false').lower() == 'true'
    file_type = request.args.get('type')

    if not user_id:
        return jsonify({'error': 'User ID is required'}), 400

    user = User.query.get(user_id)
    if not user:
        return jsonify({'error': 'User not found'}), 404

    query = File.query.filter_by(user_id=user_id)

    if parent_id:
        query = query.filter_by(parent_id=parent_id)
    else:
        query = query.filter_by(parent_id=None)

    query = query.filter_by(is_trashed=show_trashed)

    if file_type and not show_trashed:
        query = query.filter_by(file_type=file_type, is_folder=False)

    items = query.order_by(File.is_folder.desc(), File.created_at.desc()).all()

    return jsonify({
        'items': [item.to_dict() for item in items],
        'storage_info': user.get_storage_info()
    }), 200


# =====================================================
# DOWNLOAD FILE
# =====================================================
@files_bp.route('/api/files/download/<int:file_id>', methods=['GET'])
def download_file(file_id):
    user_id = request.args.get('user_id')

    if not user_id:
        return jsonify({'error': 'User ID is required'}), 400

    file = File.query.filter_by(
        id=file_id,
        user_id=user_id,
        is_folder=False
    ).first()

    if not file:
        return jsonify({'error': 'File not found'}), 404

    if not os.path.exists(file.filepath):
        return jsonify({'error': 'File does not exist on server'}), 404

    return send_file(
        file.filepath,
        as_attachment=True,
        download_name=file.original_filename,
        mimetype=file.mime_type
    )


# =====================================================
# DELETE FILE / FOLDER
# =====================================================
@files_bp.route('/api/files/delete/<int:file_id>', methods=['DELETE'])
def delete_file(file_id):
    user_id = request.args.get('user_id')
    permanent = request.args.get('permanent', 'false').lower() == 'true'

    if not user_id:
        return jsonify({'error': 'User ID is required'}), 400

    file = File.query.filter_by(id=file_id, user_id=user_id).first()
    if not file:
        return jsonify({'error': 'File not found'}), 404

    try:
        if permanent:
            if not file.is_folder and os.path.exists(file.filepath):
                os.remove(file.filepath)
            db.session.delete(file)
        else:
            file.move_to_trash()

        user = User.query.get(user_id)
        user.update_storage_used()

        db.session.commit()
        return jsonify({'message': 'File deleted successfully'}), 200

    except Exception as e:
        db.session.rollback()
        return jsonify({'error': str(e)}), 500


# =====================================================
# RESTORE FILE
# =====================================================
@files_bp.route('/api/files/restore/<int:file_id>', methods=['POST'])
def restore_file(file_id):
    user_id = request.args.get('user_id')

    if not user_id:
        return jsonify({'error': 'User ID is required'}), 400

    file = File.query.filter_by(
        id=file_id,
        user_id=user_id,
        is_trashed=True
    ).first()

    if not file:
        return jsonify({'error': 'File not found in trash'}), 404

    try:
        file.restore_from_trash()
        user = User.query.get(user_id)
        user.update_storage_used()
        db.session.commit()

        return jsonify({'message': 'File restored successfully'}), 200

    except Exception as e:
        db.session.rollback()
        return jsonify({'error': str(e)}), 500


# =====================================================
# MOVE FILE / FOLDER
# =====================================================
@files_bp.route('/api/files/move', methods=['POST'])
def move_file():
    data = request.get_json() or {}

    if 'user_id' not in data or 'file_id' not in data:
        return jsonify({'error': 'User ID and file ID are required'}), 400

    user_id = data['user_id']
    file_id = data['file_id']
    target_parent_id = data.get('target_parent_id')

    file = File.query.filter_by(
        id=file_id,
        user_id=user_id,
        is_trashed=False
    ).first()

    if not file:
        return jsonify({'error': 'File not found'}), 404

    if target_parent_id:
        target_parent = File.query.filter_by(
            id=target_parent_id,
            user_id=user_id,
            is_folder=True,
            is_trashed=False
        ).first()

        if not target_parent:
            return jsonify({'error': 'Target folder not found'}), 404

        if file.is_folder:
            current_parent = target_parent
            while current_parent:
                if current_parent.id == file_id:
                    return jsonify({'error': 'Cannot move folder into itself'}), 400
                current_parent = current_parent.parent

    existing = File.query.filter_by(
        original_filename=file.original_filename,
        parent_id=target_parent_id,
        user_id=user_id,
        is_folder=file.is_folder,
        is_trashed=False
    ).first()

    if existing and existing.id != file_id:
        return jsonify({'error': 'A file/folder with this name already exists'}), 409

    try:
        file.parent_id = target_parent_id
        file.updated_at = datetime.utcnow()
        db.session.commit()

        return jsonify({
            'message': 'File moved successfully',
            'file': file.to_dict()
        }), 200

    except Exception as e:
        db.session.rollback()
        return jsonify({'error': str(e)}), 500


# =====================================================
# RENAME FILE / FOLDER (FIXED)
# =====================================================
@files_bp.route('/api/files/rename/<int:file_id>', methods=['PUT'])
def rename_file(file_id):
    data = request.get_json() or {}

    if 'user_id' not in data or 'new_name' not in data:
        return jsonify({'error': 'User ID and new name are required'}), 400

    user_id = data['user_id']
    new_name = data['new_name'].strip()

    if not new_name:
        return jsonify({'error': 'New name cannot be empty'}), 400

    file = File.query.filter_by(
        id=file_id,
        user_id=user_id,
        is_trashed=False
    ).first()

    if not file:
        return jsonify({'error': 'File not found'}), 404

    existing = File.query.filter_by(
        original_filename=new_name,
        parent_id=file.parent_id,
        user_id=user_id,
        is_folder=file.is_folder,
        is_trashed=False
    ).first()

    if existing and existing.id != file_id:
        return jsonify({'error': 'A file/folder with this name already exists'}), 409

    try:
        # ✅ CRITICAL FIX: do NOT change stored filename
        file.original_filename = new_name
        file.updated_at = datetime.utcnow()
        db.session.commit()

        return jsonify({
            'message': 'File renamed successfully',
            'file': file.to_dict()
        }), 200

    except Exception as e:
        db.session.rollback()
        return jsonify({'error': str(e)}), 500


# =====================================================
# SEARCH FILES
# =====================================================
@files_bp.route('/api/files/search', methods=['GET'])
def search_files():
    user_id = request.args.get('user_id')
    query = request.args.get('q', '').strip()

    if not user_id:
        return jsonify({'error': 'User ID is required'}), 400

    if not query:
        return jsonify({'error': 'Search query is required'}), 400

    user = User.query.get(user_id)
    if not user:
        return jsonify({'error': 'User not found'}), 404

    files = File.query.filter(
        File.user_id == user_id,
        File.is_trashed == False,
        File.original_filename.ilike(f'%{query}%')
    ).order_by(File.created_at.desc()).all()

    return jsonify({
        'results': [file.to_dict() for file in files],
        'count': len(files)
    }), 200


# =====================================================
# RECENT FILES
# =====================================================
@files_bp.route('/api/files/recent', methods=['GET'])
def get_recent_files():
    user_id = request.args.get('user_id')
    limit = int(request.args.get('limit', 20))

    if not user_id:
        return jsonify({'error': 'User ID is required'}), 400

    user = User.query.get(user_id)
    if not user:
        return jsonify({'error': 'User not found'}), 404

    recent_files = File.query.filter_by(
        user_id=user_id,
        is_folder=False,
        is_trashed=False
    ).order_by(File.updated_at.desc()).limit(limit).all()

    return jsonify({
        'files': [file.to_dict() for file in recent_files]
    }), 200
