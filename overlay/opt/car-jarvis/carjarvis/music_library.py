"""Small, authenticated Jellyfin library view for the dashboard. Never returns keys or stream URLs."""
import re
import math
import threading
import time
import urllib.parse
import urllib.request
from .jellyfin import Jellyfin
from . import player

ID = re.compile(r'^[0-9a-fA-F]{32}$')
KINDS = {'artists': 'MusicArtist', 'albums': 'MusicAlbum', 'songs': 'Audio', 'playlists': 'Playlist'}

def valid_id(value):
    if value and not ID.fullmatch(value):
        raise ValueError('Invalid library item')
    return value

def item_view(item):
    image_id = item['Id'] if item.get('ImageTags', {}).get('Primary') else item.get('AlbumId') if item.get('AlbumPrimaryImageTag') else None
    return {'id': item['Id'], 'type': item.get('Type'), 'name': item.get('Name', 'Untitled'),
            'artist': ', '.join(item.get('Artists') or []) or item.get('AlbumArtist', ''),
            'album': item.get('Album', ''), 'duration': round(item.get('RunTimeTicks', 0) / 10000000),
            'track': item.get('IndexNumber'),
            'art': '/api/music/art?id=' + image_id if image_id and ID.fullmatch(image_id) else None}

class Library:
    def __init__(self):
        self.jf = Jellyfin()
        self.lock = threading.Lock()
        self.metadata = {}

    def stream_id(self, path):
        base, url = urllib.parse.urlsplit(self.jf.url), urllib.parse.urlsplit(path or '')
        match = re.fullmatch(r'/Audio/([0-9a-fA-F]{32})/stream', url.path)
        return match.group(1) if match and (url.scheme, url.netloc) == (base.scheme, base.netloc) else None

    def playback_times(self):
        def number(prop):
            try:
                value = player.get(prop)
                return float(value) if type(value) in (int, float) and math.isfinite(value) and value >= 0 else None
            except player.PlayerError:
                return None
        return number('time-pos'), number('duration')

    def seek(self, seconds):
        if type(seconds) not in (int, float) or not math.isfinite(seconds):
            raise ValueError('Choose a valid playback position')
        if not self.stream_id(player.current_path()):
            raise ValueError('Play a Jellyfin song before seeking')
        _, duration = self.playback_times()
        if not duration:
            raise ValueError('This song does not have a seekable duration yet')
        position = max(0, min(float(seconds), duration))
        player.seek(position)
        return {'ok': True, 'position': position}

    def queue(self, start=None):
        entries = player.get('playlist') or []
        current = next((i for i, e in enumerate(entries) if e.get('current')), 0)
        try:
            start = current if start is None else max(0, int(start))
        except (TypeError, ValueError):
            raise ValueError('Invalid queue page')
        visible = entries[start:start + 30]
        ids = [self.stream_id(e.get('filename')) for e in visible]
        with self.lock:
            needed = list(dict.fromkeys(i for i in ids if i and (i not in self.metadata or time.monotonic() - self.metadata[i][0] > 120)))
        if needed:
            for item in self.jf.get('/Items', userId=self.jf.user, Ids=','.join(needed), IncludeItemTypes='Audio', Limit=len(needed)).get('Items', []):
                with self.lock:
                    self.metadata[item['Id']] = (time.monotonic(), item_view(item))
        result = []
        for index, entry, iid in zip(range(start, start + len(visible)), visible, ids):
            with self.lock:
                cached = self.metadata.get(iid)
            info = dict(cached[1]) if cached else {'name': 'Jellyfin track' if iid else 'Other media', 'artist': '', 'duration': 0, 'art': None}
            result.append({**info, 'entry_id': entry.get('id'), 'index': index, 'current': bool(entry.get('current')), 'playable': bool(iid)})
        return {'items': result, 'total': len(entries), 'current': current, 'start': start,
                'next': start + len(visible) if start + len(visible) < len(entries) else None}

    def jump(self, entry_id):
        if type(entry_id) is not int:
            raise ValueError('Invalid queue entry')
        entries = player.get('playlist') or []
        index = next((i for i, e in enumerate(entries) if e.get('id') == entry_id), None)
        if index is None or not self.stream_id(entries[index].get('filename')):
            raise ValueError('That song is no longer in the Jellyfin queue. Refresh the queue.')
        player.set_('playlist-pos', index)
        player.set_('pause', False)
        return {'ok': True}

    def browse(self, query):
        kind = query.get('kind', 'artists')
        if kind not in KINDS:
            raise ValueError('Choose artists, albums, songs or playlists')
        artist = valid_id(query.get('artist', ''))
        album = valid_id(query.get('album', ''))
        playlist = valid_id(query.get('playlist', ''))
        try:
            start = max(0, min(1000000, int(query.get('start', 0))))
        except (TypeError, ValueError):
            raise ValueError('Invalid library page')
        if not self.jf.ready():
            return {'ready': False, 'items': [], 'total': 0, 'start': start, 'next': None,
                    'message': 'Jellyfin is not connected yet. Open the Jellyfin library setup.'}
        params = dict(userId=self.jf.user, StartIndex=start, Limit=40, SortBy='SortName', SortOrder='Ascending',
                      Fields='Album,AlbumArtist,Artists,PrimaryImageAspectRatio', EnableTotalRecordCount='true')
        search = str(query.get('q', '')).strip()[:200]
        if search:
            params['SearchTerm'] = search
        if kind == 'artists':
            result = self.jf.get('/Artists', **params)
        elif playlist:
            result = self.jf.get(f'/Playlists/{playlist}/Items', **params)
        else:
            params.update(Recursive='true', IncludeItemTypes=KINDS[kind])
            if artist:
                params['ArtistIds'] = artist
            if album:
                params['ParentId'] = album
                params['SortBy'] = 'ParentIndexNumber,IndexNumber,SortName'
            result = self.jf.get('/Items', **params)
        raw = result.get('Items', [])
        total = int(result.get('TotalRecordCount', len(raw)))
        seen, items = set(), []
        for item in raw:
            if item.get('Id') and ID.fullmatch(item['Id']) and item['Id'] not in seen:
                seen.add(item['Id']);items.append(item_view(item))
        return {'ready': True, 'kind': kind, 'items': items, 'total': total, 'start': start,
                'next': start + len(raw) if raw and start + len(raw) < total else None}

    def now(self):
        path = player.current_path()
        iid = self.stream_id(path)
        if not iid:
            return {'item': None}
        with self.lock:
            entry = self.metadata.get(iid)
        if not entry or time.monotonic() - entry[0] > 120:
            item = item_view(self.jf.get(f'/Items/{iid}', userId=self.jf.user))
            with self.lock:
                if len(self.metadata) > 100:
                    self.metadata.clear()
                self.metadata[iid] = (time.monotonic(), item)
        else:
            item = entry[1]
        position, duration = self.playback_times()
        return {'item': item, 'playing': player.is_playing(), 'position': position, 'duration': duration}

    def artwork(self, iid):
        valid_id(iid)
        if not iid or not self.jf.ready():
            raise ValueError('Artwork unavailable')
        request = urllib.request.Request(f'{self.jf.url}/Items/{iid}/Images/Primary?maxWidth=400&quality=85', headers=self.jf.auth_header())
        with urllib.request.urlopen(request, timeout=8) as response:
            ctype = response.headers.get('Content-Type', '')
            if ctype.split(';')[0] not in ('image/jpeg', 'image/png', 'image/webp'):
                raise ValueError('Artwork unavailable')
            data = response.read(3 * 1024 * 1024 + 1)
            if len(data) > 3 * 1024 * 1024:
                raise ValueError('Artwork is too large')
            return data, ctype
