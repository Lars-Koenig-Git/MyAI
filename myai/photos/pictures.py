"""The pictures of one found photo: the small and the large view, and the original as it lies in the folder.

Used by the pages of this device (myai.photos.routes) and for the paired phone (myai.photos.remote). Every call names
the owner; nothing outside that person's readable photos comes back.
"""

from collections import OrderedDict
import io
import threading

from sqlalchemy import select

from myai.app.guard import folder_reads
from myai.base.attachment_refs import display_filename
from myai.base.database import GalleryImage, PhotoFile, PhotoFolder
from myai.photos import files, index

SIZES = {'small': 320, 'large': 1600}
CACHE_BYTES = 64 * 1024 * 1024
_previews = OrderedDict()
_preview_bytes = 0
_preview_lock = threading.Lock()


class TooLarge(ValueError):
    pass


def _cached(key):
    with _preview_lock:
        data = _previews.get(key)
        if data is not None:
            _previews.move_to_end(key)
        return data


def _remember(key, data):
    global _preview_bytes
    with _preview_lock:
        if key in _previews:
            return
        _previews[key] = data
        _preview_bytes += len(data)
        while _preview_bytes > CACHE_BYTES and _previews:
            _, old = _previews.popitem(last=False)
            _preview_bytes -= len(old)


def forget_previews():
    global _preview_bytes
    with _preview_lock:
        _previews.clear()
        _preview_bytes = 0


def _folder_photo(sessions, owner, file_id):
    with sessions() as db:
        row = db.execute(
            select(PhotoFile.relpath, PhotoFile.sha256, PhotoFolder.path)
            .join(PhotoFolder, PhotoFolder.id == PhotoFile.folder_id)
            .where(PhotoFile.id == file_id, PhotoFile.owner == owner, PhotoFile.state == 'ok')
        ).first()
    if row is None:
        raise LookupError('Foto nicht gefunden')
    return row


def _jpeg(content, name, size):
    picture = files.picture(content, name, SIZES[size])
    output = io.BytesIO()
    picture.save(output, 'JPEG', quality=82, comment=b'')  # nothing the file said about itself goes on
    return output.getvalue()


def preview(sessions, owner, file_id, size):
    """A photo of the person's folders as a JPEG, at most SIZES[size] wide and high."""
    row = _folder_photo(sessions, owner, file_id)
    key = (owner, row.sha256, size)
    data = _cached(key)
    if data is None:
        try:
            path = index._file_path(row.path, row.relpath)
            # At most two photos are decoded at once, previews and background reading together.
            with files.working:
                with folder_reads(row.path):
                    content = files.read_bytes(path)
                data = _jpeg(content, path.name, size)
                del content
        except (files.Unreadable, OSError):
            raise LookupError('Foto nicht gefunden') from None
        _remember(key, data)
    return data


def original(sessions, owner, file_id):
    """(name, bytes): the photo as it lies in the folder, read only, byte for byte."""
    row = _folder_photo(sessions, owner, file_id)
    try:
        path = index._file_path(row.path, row.relpath)
        # Like the previews: at most two photos at once, each at most files.MAX_FILE_BYTES.
        with files.working:
            with folder_reads(row.path):
                content = files.read_bytes(path, files.MAX_FILE_BYTES)
                # Raw bytes leave MyAI here: if the file was swapped for something else between the folder
                # check and the read (a link on a shared folder), only a photo may still go out.
                if not files.looks_like_photo(content):
                    raise files.Unreadable('kein Foto')
    except files.Unreadable as error:
        if str(error) == 'zu groß':
            raise TooLarge('Das Foto ist zu groß zum Herunterladen.') from None
        raise LookupError('Foto nicht gefunden') from None
    except OSError:
        raise LookupError('Foto nicht gefunden') from None
    return display_filename(path.name, 'Foto'), content


def gallery_picture(sessions, owner, image_id, size=None):
    """A picture of the Galerie as a JPEG preview, or with ``size`` None its file as (name, bytes)."""
    from myai.api.gallery.gallery_routes import _gallery_image_path

    with sessions() as db:
        filename = db.execute(
            index.gallery_pictures(owner, GalleryImage.filename).where(GalleryImage.id == image_id)
        ).scalar()
    if filename is None:
        raise LookupError('Foto nicht gefunden')
    key = (owner, '#gallery', filename, size)
    if size is not None and (data := _cached(key)) is not None:
        return data
    try:
        path = _gallery_image_path(filename)
        with files.working:
            content = files.read_bytes(path, files.MAX_FILE_BYTES)
            if size is None:
                if not files.looks_like_photo(content):
                    raise files.Unreadable('kein Foto')
                return display_filename(filename, 'Foto'), content
            data = _jpeg(content, filename, size)
    except files.Unreadable as error:
        if str(error) == 'zu groß':
            raise TooLarge('Das Foto ist zu groß zum Herunterladen.') from None
        raise LookupError('Foto nicht gefunden') from None
    except Exception as error:  # an unsafe or vanished file name
        raise LookupError('Foto nicht gefunden') from error
    _remember(key, data)
    return data
