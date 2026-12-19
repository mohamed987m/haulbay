"""Grouping the playlists detected in one tab.

The extension reports every playlist the tab loaded: the master and the
variant (and audio) playlists the player picked from it. `group_streams`
turns that list into one entry per video:
- a playlist whose URL is listed inside a detected master (as a variant or
  a rendition) goes under that master; the master wins and its qualities
  are the ones to offer;
- the same playlist seen twice (also re-signed: compared by stable key)
  is one entry;
- a variant whose master was never seen stays an entry of its own;
- different videos stay different entries; the order is the order in which
  each entry was first seen.
Pure: the caller fetches and parses the playlists (None when it could not).
"""

from __future__ import annotations

from dataclasses import dataclass, field

from .keys import stable_url_key
from .playlist import MasterPlaylist


@dataclass
class StreamGroup:
    url: str                       # the master if one was seen, else the playlist
    playlist: object | None        # its parsed playlist (None: not readable)
    members: list[str] = field(default_factory=list)   # every detected URL in it

    @property
    def is_master(self) -> bool:
        return isinstance(self.playlist, MasterPlaylist)


def _children(master: MasterPlaylist) -> set:
    keys = {stable_url_key(v.uri) for v in master.variants if v.uri}
    keys |= {stable_url_key(r.uri) for r in master.renditions if r.uri}
    return keys


def group_streams(items: list[tuple[str, object | None]]) -> list[StreamGroup]:
    """`items`: (url, parsed playlist or None) in the order they were detected."""
    owner: dict = {}            # child stable key -> master stable key
    for url, parsed in items:
        if isinstance(parsed, MasterPlaylist):
            for child in _children(parsed):
                owner.setdefault(child, stable_url_key(url))
    groups: dict = {}           # group stable key -> StreamGroup
    order: list = []
    for url, parsed in items:
        key = stable_url_key(url)
        if isinstance(parsed, MasterPlaylist):
            group_key = key
        else:
            group_key = owner.get(key, key)
        group = groups.get(group_key)
        if group is None:
            group = StreamGroup(url=url, playlist=parsed)
            groups[group_key] = group
            order.append(group_key)
        elif isinstance(parsed, MasterPlaylist) and not group.is_master:
            group.url, group.playlist = url, parsed        # the master wins
        if url not in group.members:
            group.members.append(url)
    return [groups[k] for k in order]
