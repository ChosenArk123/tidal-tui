"""Publish this app to Linux desktop media widgets and media keys."""
import asyncio
import os

from dbus_next import DBusError, Variant
from dbus_next.aio import MessageBus
from dbus_next.constants import PropertyAccess
from dbus_next.service import ServiceInterface, dbus_property, method, signal

READ = PropertyAccess.READ
PATH = "/org/mpris/MediaPlayer2"
LOOP_STATUS = {"off": "None", "one": "Track", "all": "Playlist"}


class Root(ServiceInterface):
    def __init__(self, app):
        super().__init__("org.mpris.MediaPlayer2")
        self.app = app

    @method()
    def Raise(self):
        pass

    @method()
    def Quit(self):
        self.app.exit()

    @dbus_property(access=READ)
    def Identity(self) -> 's':
        return "TIDAL TUI"

    @dbus_property(access=READ)
    def DesktopEntry(self) -> 's':
        return "tidal-tui"

    @dbus_property(access=READ)
    def CanQuit(self) -> 'b':
        return True

    @dbus_property(access=READ)
    def CanRaise(self) -> 'b':
        return False

    @dbus_property(access=READ)
    def HasTrackList(self) -> 'b':
        return False

    @dbus_property(access=READ)
    def SupportedUriSchemes(self) -> 'as':
        return []

    @dbus_property(access=READ)
    def SupportedMimeTypes(self) -> 'as':
        return []


class MediaPlayer(ServiceInterface):
    def __init__(self, app):
        super().__init__("org.mpris.MediaPlayer2.Player")
        self.app = app
        self.previous = {}

    @method()
    def Next(self):
        if self.CanGoNext:
            self.app.action_next()

    @method()
    def Previous(self):
        if self.CanGoPrevious:
            self.app.action_previous()

    @method()
    def Pause(self):
        if self.app.current and not self.app.paused:
            self.app.action_pause()

    @method()
    def Play(self):
        if self.app.stopped and self.app.current:
            self.app.play_index(self.app.index)
        elif self.app.paused:
            self.app.action_pause()
        elif not self.app.current and self.app.queue:
            self.app.play_index(0)

    @method()
    def PlayPause(self):
        if self.app.stopped or not self.app.current:
            self.Play()
        else:
            self.app.action_pause()

    @method()
    def Stop(self):
        self.app.action_stop()

    @method()
    def Seek(self, Offset: 'x'):
        self.app.action_seek(Offset / 1_000_000)

    @method()
    def SetPosition(self, TrackId: 'o', Position: 'x'):
        current = self.app.current
        if current and TrackId == self.Metadata["mpris:trackid"].value and 0 <= Position <= current.duration * 1_000_000:
            self.app.action_seek(Position / 1_000_000 - self.app.position)

    @signal()
    def Seeked(self, position) -> 'x':
        return position

    @dbus_property(access=READ)
    def PlaybackStatus(self) -> 's':
        if not self.app.current or self.app.stopped:
            return "Stopped"
        return "Paused" if self.app.paused else "Playing"

    @dbus_property(access=READ)
    def Metadata(self) -> 'a{sv}':
        track = self.app.current
        if not track:
            return {}
        result = {
            "mpris:trackid": Variant('o', PATH + "/track/t" + track.id.encode().hex()),
            "mpris:length": Variant('x', track.duration * 1_000_000),
            "xesam:title": Variant('s', track.title),
            "xesam:artist": Variant('as', [track.artist]),
            "xesam:album": Variant('s', track.album),
            "xesam:url": Variant('s', "https://tidal.com/track/" + track.id),
        }
        if track.cover_url:
            result["mpris:artUrl"] = Variant('s', track.cover_url)
        return result

    @dbus_property()
    def Volume(self) -> 'd':
        return self.app.volume / 100

    @Volume.setter
    def Volume(self, value: 'd'):
        self.app.action_volume(max(0, min(100, value * 100)) - self.app.volume)

    @dbus_property()
    def Shuffle(self) -> 'b':
        return self.app.shuffled

    @Shuffle.setter
    def Shuffle(self, value: 'b'):
        if value != self.app.shuffled:
            self.app.action_shuffle()

    @dbus_property()
    def LoopStatus(self) -> 's':
        return LOOP_STATUS[self.app.repeat_mode]

    @LoopStatus.setter
    def LoopStatus(self, value: 's'):
        for mode, name in LOOP_STATUS.items():
            if name == value:
                self.app.set_repeat(mode)
                return
        raise DBusError("org.freedesktop.DBus.Error.InvalidArgs", "Unknown repeat mode")

    @dbus_property()
    def Rate(self) -> 'd':
        return 1.0

    @Rate.setter
    def Rate(self, value: 'd'):
        if value != 1.0:
            raise DBusError("org.freedesktop.DBus.Error.NotSupported", "Only normal playback speed is supported")

    @dbus_property(access=READ)
    def Position(self) -> 'x':
        return int(self.app.position * 1_000_000)

    @dbus_property(access=READ)
    def MinimumRate(self) -> 'd':
        return 1.0

    @dbus_property(access=READ)
    def MaximumRate(self) -> 'd':
        return 1.0

    @dbus_property(access=READ)
    def CanGoNext(self) -> 'b':
        return self.app.index + 1 < len(self.app.queue) or (bool(self.app.queue) and self.app.repeat_mode == "all")

    @dbus_property(access=READ)
    def CanGoPrevious(self) -> 'b':
        return self.app.index > 0 or (self.app.index == 0 and self.app.repeat_mode == "all")

    @dbus_property(access=READ)
    def CanPlay(self) -> 'b':
        return bool(self.app.current or self.app.queue)

    @dbus_property(access=READ)
    def CanPause(self) -> 'b':
        return bool(self.app.current)

    @dbus_property(access=READ)
    def CanSeek(self) -> 'b':
        return bool(self.app.current) and not self.app.stopped

    @dbus_property(access=READ)
    def CanControl(self) -> 'b':
        return True

    def publish(self):
        values = {key: getattr(self, key) for key in (
            "PlaybackStatus", "Metadata", "Volume", "Shuffle", "LoopStatus",
            "CanGoNext", "CanGoPrevious", "CanPlay", "CanPause", "CanSeek")}
        changed = {key: value for key, value in values.items() if self.previous.get(key) != value}
        if changed:
            self.emit_properties_changed(changed)
            self.previous = values


class Mpris:
    def __init__(self, app):
        self.root = Root(app)
        self.player = MediaPlayer(app)
        self.bus = None
        self.name = f"org.mpris.MediaPlayer2.tidal_tui.instance{os.getpid()}"

    async def start(self):
        try:
            async with asyncio.timeout(3):
                self.bus = await MessageBus().connect()
                self.bus.export(PATH, self.root)
                self.bus.export(PATH, self.player)
                await self.bus.request_name(self.name)
        except Exception:
            self.close()
            return False
        return True

    def close(self):
        if self.bus:
            self.bus.disconnect()
            self.bus = None
