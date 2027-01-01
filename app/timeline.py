"""Multi-clip timeline model with trims, splits, transitions, speed ramps, PiP, and FIT sync."""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import List, Optional, Tuple

from app.fit_parser import HighlightMarker, TelemetrySeries
from app.video_probe import MediaInfo

SUPPORTED_TRANSITIONS: Tuple[str, ...] = (
    "none",
    "fade",
    "dissolve",
    "smoothleft",
    "smoothright",
    "wipeleft",
    "wiperight",
    "circleopen",
    "fadeblack",
)

MIN_SPEED = 0.5
MAX_SPEED = 8.0
MIN_CLIP_DURATION = 0.1


@dataclass
class TimelineClip:
    """Single video clip segment placed on the primary timeline."""

    source_path: str
    media_info: MediaInfo
    in_point: float = 0.0
    out_point: Optional[float] = None
    speed: float = 1.0
    transition_in: str = "none"
    transition_duration: float = 0.0
    label: str = ""
    id: str = field(default_factory=lambda: uuid.uuid4().hex[:10])

    def __post_init__(self) -> None:
        if self.out_point is None or self.out_point <= 0.0:
            self.out_point = max(MIN_CLIP_DURATION, self.media_info.duration)
        self.in_point = max(0.0, min(self.in_point, self.media_info.duration))
        self.out_point = max(
            self.in_point + MIN_CLIP_DURATION,
            min(self.out_point, max(self.media_info.duration, self.in_point + MIN_CLIP_DURATION)),
        )
        self.speed = max(MIN_SPEED, min(MAX_SPEED, float(self.speed)))
        if self.transition_in not in SUPPORTED_TRANSITIONS:
            self.transition_in = "none"
        if self.transition_in == "none":
            self.transition_duration = 0.0
        else:
            self.transition_duration = max(0.0, float(self.transition_duration))
        if not self.label:
            self.label = Path(self.source_path).name

    @property
    def source_duration(self) -> float:
        assert self.out_point is not None
        return max(0.0, self.out_point - self.in_point)

    @property
    def output_duration(self) -> float:
        return self.source_duration / self.speed

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "source_path": self.source_path,
            "media_info": self.media_info.to_dict(),
            "in_point": self.in_point,
            "out_point": self.out_point,
            "speed": self.speed,
            "transition_in": self.transition_in,
            "transition_duration": self.transition_duration,
            "label": self.label,
        }

    @classmethod
    def from_dict(cls, data: dict) -> "TimelineClip":
        return cls(
            id=str(data.get("id") or uuid.uuid4().hex[:10]),
            source_path=str(data["source_path"]),
            media_info=MediaInfo.from_dict(data["media_info"]),
            in_point=float(data.get("in_point", 0.0)),
            out_point=float(data["out_point"]) if data.get("out_point") is not None else None,
            speed=float(data.get("speed", 1.0)),
            transition_in=str(data.get("transition_in", "none")),
            transition_duration=float(data.get("transition_duration", 0.0)),
            label=str(data.get("label", "")),
        )


@dataclass
class PipClip:
    """Optional secondary Picture-in-Picture (e.g. rear-facing camera) track."""

    source_path: str
    media_info: MediaInfo
    timeline_offset_s: float = 0.0  # Timeline time when PiP source_time=in_point starts
    in_point: float = 0.0
    out_point: Optional[float] = None
    x: float = 0.72  # Normalized [0..1]
    y: float = 0.04
    width: float = 0.25
    height: float = 0.25
    horizontal_flip: bool = False  # Mirror toggle for rear-facing cameras
    opacity: float = 1.0
    mute_audio: bool = True
    enabled: bool = True

    def __post_init__(self) -> None:
        if self.out_point is None or self.out_point <= 0.0:
            self.out_point = max(MIN_CLIP_DURATION, self.media_info.duration)
        self.opacity = max(0.1, min(1.0, float(self.opacity)))

    def source_time_at(self, timeline_time: float) -> Optional[float]:
        """Return source seconds in PiP clip for a given timeline time, or None if inactive."""
        if not self.enabled:
            return None
        local = timeline_time - self.timeline_offset_s + self.in_point
        assert self.out_point is not None
        if local < self.in_point or local > self.out_point:
            return None
        return local

    def to_dict(self) -> dict:
        return {
            "source_path": self.source_path,
            "media_info": self.media_info.to_dict(),
            "timeline_offset_s": self.timeline_offset_s,
            "in_point": self.in_point,
            "out_point": self.out_point,
            "x": self.x,
            "y": self.y,
            "width": self.width,
            "height": self.height,
            "horizontal_flip": self.horizontal_flip,
            "opacity": self.opacity,
            "mute_audio": self.mute_audio,
            "enabled": self.enabled,
        }

    @classmethod
    def from_dict(cls, data: dict) -> "PipClip":
        return cls(
            source_path=str(data["source_path"]),
            media_info=MediaInfo.from_dict(data["media_info"]),
            timeline_offset_s=float(data.get("timeline_offset_s", 0.0)),
            in_point=float(data.get("in_point", 0.0)),
            out_point=float(data["out_point"]) if data.get("out_point") is not None else None,
            x=float(data.get("x", 0.72)),
            y=float(data.get("y", 0.04)),
            width=float(data.get("width", 0.25)),
            height=float(data.get("height", 0.25)),
            horizontal_flip=bool(data.get("horizontal_flip", False)),
            opacity=float(data.get("opacity", 1.0)),
            mute_audio=bool(data.get("mute_audio", True)),
            enabled=bool(data.get("enabled", True)),
        )


@dataclass(frozen=True)
class ClipSegment:
    """Resolved position of a TimelineClip on the composite output timeline."""

    clip_index: int
    clip: TimelineClip
    timeline_start: float
    timeline_end: float
    effective_transition_in: float
    xfade_offset: float  # FFmpeg xfade offset relative to accumulated stream


@dataclass(frozen=True)
class SourceTimeMapping:
    """Exact mapping from an output timeline timestamp back to source video & UTC time."""

    clip_index: int
    clip: TimelineClip
    timeline_time_s: float
    source_time_s: float
    source_utc: Optional[float]


@dataclass(frozen=True)
class TransitionBlend:
    """Active transition state when timeline_time lies inside an xfade overlap."""

    outgoing_clip: TimelineClip
    outgoing_source_time_s: float
    incoming_clip: TimelineClip
    incoming_source_time_s: float
    transition: str
    progress: float  # 0.0 (all outgoing) .. 1.0 (all incoming)


@dataclass(frozen=True)
class TimelineHighlight:
    """Telemetry highlight projected onto the composite timeline."""

    timeline_time_s: float
    marker: HighlightMarker


@dataclass
class AudioTrack:
    """Imported MP3 / background music track mixed with GoPro camera audio."""

    source_path: str
    duration: float = 0.0
    enabled: bool = True
    start_offset_s: float = 0.0  # Timeline time where music begins
    trim_in_s: float = 0.0  # Start point inside audio file
    volume: float = 0.45  # 0.0 .. 1.5
    loop: bool = True
    fade_in_s: float = 1.5
    fade_out_s: float = 2.5

    def __post_init__(self) -> None:
        self.duration = max(0.0, float(self.duration))
        self.start_offset_s = max(0.0, float(self.start_offset_s))
        self.trim_in_s = max(0.0, float(self.trim_in_s))
        self.volume = max(0.0, min(1.5, float(self.volume)))
        self.fade_in_s = max(0.0, min(30.0, float(self.fade_in_s)))
        self.fade_out_s = max(0.0, min(30.0, float(self.fade_out_s)))

    def to_dict(self) -> dict:
        return {
            "source_path": self.source_path,
            "duration": self.duration,
            "enabled": self.enabled,
            "start_offset_s": self.start_offset_s,
            "trim_in_s": self.trim_in_s,
            "volume": self.volume,
            "loop": self.loop,
            "fade_in_s": self.fade_in_s,
            "fade_out_s": self.fade_out_s,
        }

    @classmethod
    def from_dict(cls, data: dict) -> "AudioTrack":
        return cls(
            source_path=str(data["source_path"]),
            duration=float(data.get("duration", 0.0)),
            enabled=bool(data.get("enabled", True)),
            start_offset_s=float(data.get("start_offset_s", 0.0)),
            trim_in_s=float(data.get("trim_in_s", 0.0)),
            volume=float(data.get("volume", 0.45)),
            loop=bool(data.get("loop", True)),
            fade_in_s=float(data.get("fade_in_s", 1.5)),
            fade_out_s=float(data.get("fade_out_s", 2.5)),
        )


def _smoothstep(x: float) -> float:
    t = max(0.0, min(1.0, x))
    return t * t * (3.0 - 2.0 * t)


@dataclass
class IntroOutroSettings:
    """Intro/outro black fade-in/out (0..3s) and optional start/end brand/club logo overlay."""

    fade_in_s: float = 0.0  # 0.0 .. 3.0s video + audio fade-in from black
    fade_out_s: float = 0.0  # 0.0 .. 3.0s video + audio fade-out to black
    intro_logo_path: Optional[str] = None
    outro_logo_path: Optional[str] = None
    logo_duration_s: float = 2.0  # Fallback duration when fade_in/out < 1.0s
    logo_scale: float = 0.30  # 0.12 .. 0.65 fraction of frame height
    logo_dim_bg: float = 0.45  # 0.0 .. 0.85 subtle dark scrim behind centered logo

    def __post_init__(self) -> None:
        self.fade_in_s = max(0.0, min(5.0, float(self.fade_in_s)))
        self.fade_out_s = max(0.0, min(5.0, float(self.fade_out_s)))
        self.logo_duration_s = max(0.5, min(6.0, float(self.logo_duration_s)))
        self.logo_scale = max(0.12, min(0.65, float(self.logo_scale)))
        self.logo_dim_bg = max(0.0, min(0.85, float(self.logo_dim_bg)))
        self.intro_logo_path = str(self.intro_logo_path).strip() or None if self.intro_logo_path else None
        self.outro_logo_path = str(self.outro_logo_path).strip() or None if self.outro_logo_path else None

    def has_fades(self) -> bool:
        return self.fade_in_s >= 0.05 or self.fade_out_s >= 0.05

    def has_logos(self) -> bool:
        return bool(self.intro_logo_path or self.outro_logo_path)

    def is_active(self) -> bool:
        return self.has_fades() or self.has_logos()

    def intro_slate_s(self) -> float:
        """Duration of the dedicated black Start Logo slate played BEFORE video begins."""
        if not self.intro_logo_path:
            return 0.0
        return self.fade_in_s if self.fade_in_s >= 1.0 else self.logo_duration_s

    def outro_slate_s(self) -> float:
        """Duration of the dedicated black End Logo slate played AFTER video finishes fading out."""
        if not self.outro_logo_path:
            return 0.0
        return self.fade_out_s if self.fade_out_s >= 1.0 else self.logo_duration_s

    def video_fade_in_s(self, video_dur: float) -> float:
        """Fade-in duration applied to the ride video itself (right after any Start Logo slate)."""
        if video_dur <= 0.2:
            return 0.0
        if self.fade_in_s >= 0.05:
            return min(self.fade_in_s, video_dur * 0.40)
        if self.intro_logo_path:
            # Smooth short reveal from black after the Start Logo slate even when fade slider is 0
            return min(0.75, video_dur * 0.30)
        return 0.0

    def video_fade_out_s(self, video_dur: float) -> float:
        """Fade-out duration applied to the ride video itself (right before any End Logo slate)."""
        if video_dur <= 0.2:
            return 0.0
        if self.fade_out_s >= 0.05:
            return min(self.fade_out_s, video_dur * 0.40)
        if self.outro_logo_path:
            return min(0.75, video_dur * 0.30)
        return 0.0

    def intro_logo_alpha_at(self, output_t: float, video_dur: float) -> float:
        """Alpha [0..1] of the Start Logo on its dedicated pre-video black slate [0 .. intro_slate_s]."""
        win = self.intro_slate_s()
        if win <= 0.0 or output_t < 0.0 or output_t >= win:
            return 0.0
        ramp_in = min(0.45, win * 0.25)
        ramp_out = min(0.55, win * 0.30)
        if output_t < ramp_in and ramp_in > 1e-4:
            return _smoothstep(output_t / ramp_in)
        if output_t > win - ramp_out and ramp_out > 1e-4:
            return _smoothstep((win - output_t) / ramp_out)
        return 1.0

    def outro_logo_alpha_at(self, output_t: float, video_dur: float) -> float:
        """Alpha [0..1] of the End Logo on its dedicated post-video black slate [intro+video .. total]."""
        win = self.outro_slate_s()
        if win <= 0.0:
            return 0.0
        start = self.intro_slate_s() + max(0.0, video_dur)
        end = start + win
        if output_t <= start or output_t > end:
            return 0.0
        local_t = output_t - start
        ramp_in = min(0.50, win * 0.28)
        ramp_out = min(0.45, win * 0.25)
        if local_t < ramp_in and ramp_in > 1e-4:
            return _smoothstep(local_t / ramp_in)
        if local_t > win - ramp_out and ramp_out > 1e-4:
            return _smoothstep((win - local_t) / ramp_out)
        return 1.0

    def hud_alpha_at(self, output_t: float, video_dur: float) -> float:
        """Telemetry HUD opacity: hidden (0.0) on logo slates, fading in/out smoothly with the ride video."""
        if video_dur <= 0.2:
            return 0.0
        in_slate = self.intro_slate_s()
        vid_t = output_t - in_slate
        if vid_t < 0.0 or vid_t > video_dur:
            return 0.0
        alpha = 1.0
        eff_in = self.video_fade_in_s(video_dur)
        if eff_in >= 0.05 and vid_t < eff_in:
            alpha = min(alpha, _smoothstep(vid_t / eff_in))
        eff_out = self.video_fade_out_s(video_dur)
        rem = video_dur - vid_t
        if eff_out >= 0.05 and rem < eff_out:
            alpha = min(alpha, _smoothstep(rem / eff_out))
        return max(0.0, min(1.0, alpha))

    def video_black_opacity_at(self, output_t: float, video_dur: float) -> float:
        """Black opacity for live preview: 1.0 on logo slates, fading cleanly in/out on ride video."""
        if video_dur <= 0.2:
            return 0.0
        in_slate = self.intro_slate_s()
        vid_t = output_t - in_slate
        if vid_t < 0.0 or vid_t > video_dur:
            return 1.0
        dark = 0.0
        eff_in = self.video_fade_in_s(video_dur)
        if eff_in >= 0.05 and vid_t < eff_in:
            dark = max(dark, 1.0 - max(0.0, vid_t / eff_in))
        eff_out = self.video_fade_out_s(video_dur)
        rem = video_dur - vid_t
        if eff_out >= 0.05 and rem < eff_out:
            dark = max(dark, 1.0 - max(0.0, rem / eff_out))
        return max(0.0, min(1.0, dark))

    def to_dict(self) -> dict:
        return {
            "fade_in_s": self.fade_in_s,
            "fade_out_s": self.fade_out_s,
            "intro_logo_path": self.intro_logo_path,
            "outro_logo_path": self.outro_logo_path,
            "logo_duration_s": self.logo_duration_s,
            "logo_scale": self.logo_scale,
            "logo_dim_bg": self.logo_dim_bg,
        }

    @classmethod
    def from_dict(cls, data: dict) -> "IntroOutroSettings":
        return cls(
            fade_in_s=float(data.get("fade_in_s", 0.0)),
            fade_out_s=float(data.get("fade_out_s", 0.0)),
            intro_logo_path=data.get("intro_logo_path") or None,
            outro_logo_path=data.get("outro_logo_path") or None,
            logo_duration_s=float(data.get("logo_duration_s", 2.0)),
            logo_scale=float(data.get("logo_scale", 0.30)),
            logo_dim_bg=float(data.get("logo_dim_bg", 0.45)),
        )


class Timeline:
    """Multi-clip timeline supporting trims, splits, transitions, speed changes, PiP, music mix, and intro/outro."""

    def __init__(
        self,
        clips: Optional[List[TimelineClip]] = None,
        pip_clip: Optional[PipClip] = None,
        audio_track: Optional[AudioTrack] = None,
        gopro_audio_volume: float = 1.0,
        telemetry_offset_s: float = 0.0,
        intro_outro: Optional[IntroOutroSettings] = None,
    ) -> None:
        self.clips: List[TimelineClip] = list(clips or [])
        self.pip_clip: Optional[PipClip] = pip_clip
        self.audio_track: Optional[AudioTrack] = audio_track
        self.gopro_audio_volume: float = max(0.0, min(1.5, float(gopro_audio_volume)))
        self.telemetry_offset_s: float = float(telemetry_offset_s)
        self.intro_outro: IntroOutroSettings = intro_outro or IntroOutroSettings()

    def intro_slate_duration(self) -> float:
        return self.intro_outro.intro_slate_s() if (self.intro_outro and self.clips) else 0.0

    def outro_slate_duration(self) -> float:
        return self.intro_outro.outro_slate_s() if (self.intro_outro and self.clips) else 0.0

    def output_duration(self) -> float:
        """Total output duration including dedicated pre-video Start Logo and post-video End Logo slates."""
        vid_dur = self.total_duration()
        if vid_dur <= 0.0:
            return 0.0
        return vid_dur + self.intro_slate_duration() + self.outro_slate_duration()

    def add_clip(
        self,
        media_info: MediaInfo,
        transition_in: str = "none",
        transition_duration: float = 0.0,
        speed: float = 1.0,
        label: str = "",
    ) -> TimelineClip:
        clip = TimelineClip(
            source_path=media_info.path,
            media_info=media_info,
            in_point=0.0,
            out_point=media_info.duration,
            speed=speed,
            transition_in=transition_in if self.clips else "none",
            transition_duration=transition_duration if self.clips else 0.0,
            label=label,
        )
        self.clips.append(clip)
        return clip

    def remove_clip(self, index: int) -> TimelineClip:
        if not (0 <= index < len(self.clips)):
            raise IndexError(f"Clip index out of range: {index}")
        removed = self.clips.pop(index)
        if self.clips:
            self.clips[0].transition_in = "none"
            self.clips[0].transition_duration = 0.0
        return removed

    def move_clip(self, from_index: int, to_index: int) -> None:
        if not (0 <= from_index < len(self.clips)) or not (0 <= to_index < len(self.clips)):
            raise IndexError("Clip reorder index out of range.")
        if from_index == to_index:
            return
        clip = self.clips.pop(from_index)
        self.clips.insert(to_index, clip)
        if self.clips:
            self.clips[0].transition_in = "none"
            self.clips[0].transition_duration = 0.0

    def trim_clip(self, index: int, in_point: float, out_point: float) -> None:
        clip = self.clips[index]
        max_dur = max(clip.media_info.duration, MIN_CLIP_DURATION)
        new_in = max(0.0, min(in_point, max_dur - MIN_CLIP_DURATION))
        new_out = max(new_in + MIN_CLIP_DURATION, min(out_point, max_dur))
        clip.in_point = new_in
        clip.out_point = new_out

    def set_clip_speed(self, index: int, speed: float) -> None:
        clip = self.clips[index]
        clip.speed = max(MIN_SPEED, min(MAX_SPEED, float(speed)))

    def set_clip_transition(self, index: int, transition: str, duration: float = 0.5) -> None:
        clip = self.clips[index]
        if index == 0 or transition == "none" or transition not in SUPPORTED_TRANSITIONS:
            clip.transition_in = "none"
            clip.transition_duration = 0.0
        else:
            clip.transition_in = transition
            clip.transition_duration = max(0.05, float(duration))

    def split_clip_at(self, timeline_time: float) -> Optional[Tuple[TimelineClip, TimelineClip]]:
        """Split the clip at `timeline_time` into two contiguous clips."""
        mapping = self.map_timeline_time(timeline_time)
        if mapping is None:
            return None

        clip = mapping.clip
        src_t = mapping.source_time_s
        assert clip.out_point is not None

        if src_t - clip.in_point < MIN_CLIP_DURATION or clip.out_point - src_t < MIN_CLIP_DURATION:
            return None

        right_clip = TimelineClip(
            source_path=clip.source_path,
            media_info=clip.media_info,
            in_point=src_t,
            out_point=clip.out_point,
            speed=clip.speed,
            transition_in="none",
            transition_duration=0.0,
            label=f"{clip.label} (2)",
        )
        clip.out_point = src_t
        self.clips.insert(mapping.clip_index + 1, right_clip)
        return (clip, right_clip)

    def segments(self) -> List[ClipSegment]:
        """Compute exact timeline start/end positions with clamped xfade overlaps."""
        result: List[ClipSegment] = []
        cursor = 0.0
        prev_out_dur = 0.0

        for idx, clip in enumerate(self.clips):
            out_dur = clip.output_duration
            if idx == 0 or clip.transition_in == "none" or clip.transition_duration <= 0.0:
                eff_trans = 0.0
            else:
                # Clamp transition to <= 45% of the shorter adjacent clip so xfade never fails.
                max_safe = 0.45 * min(prev_out_dur, out_dur)
                eff_trans = max(0.0, min(clip.transition_duration, max_safe))

            start = max(0.0, cursor - eff_trans)
            end = start + out_dur
            result.append(
                ClipSegment(
                    clip_index=idx,
                    clip=clip,
                    timeline_start=start,
                    timeline_end=end,
                    effective_transition_in=eff_trans,
                    xfade_offset=start,
                )
            )
            cursor = end
            prev_out_dur = out_dur

        return result

    def total_duration(self) -> float:
        segs = self.segments()
        return segs[-1].timeline_end if segs else 0.0

    def map_timeline_time(self, timeline_time: float) -> Optional[SourceTimeMapping]:
        """Map an output timeline timestamp to the exact source clip & UTC timestamp.

        During a crossfade overlap between clip i-1 and clip i, timestamps before the
        transition midpoint follow clip i-1 and timestamps at/after the midpoint follow
        clip i, maintaining smooth, monotonic sync across cuts, trims, fades, and speed ramps.
        """
        segs = self.segments()
        if not segs:
            return None

        t = max(0.0, min(timeline_time, segs[-1].timeline_end))
        chosen = segs[-1]

        for idx, seg in enumerate(segs):
            # Effective ownership boundary against the next clip's xfade overlap
            if idx + 1 < len(segs):
                next_seg = segs[idx + 1]
                overlap_start = next_seg.timeline_start
                overlap_end = seg.timeline_end
                boundary = (overlap_start + overlap_end) / 2.0
            else:
                boundary = seg.timeline_end + 1e-6

            if t < boundary:
                chosen = seg
                break

        local_out = max(0.0, t - chosen.timeline_start)
        src_t = chosen.clip.in_point + local_out * chosen.clip.speed
        assert chosen.clip.out_point is not None
        src_t = max(chosen.clip.in_point, min(src_t, chosen.clip.out_point))

        base_utc = chosen.clip.media_info.creation_timestamp
        src_utc = (base_utc + src_t) if base_utc is not None else None

        return SourceTimeMapping(
            clip_index=chosen.clip_index,
            clip=chosen.clip,
            timeline_time_s=t,
            source_time_s=src_t,
            source_utc=src_utc,
        )

    def transition_at(self, timeline_time: float) -> Optional[TransitionBlend]:
        """Return active TransitionBlend if `timeline_time` falls inside a clip transition overlap."""
        segs = self.segments()
        if len(segs) < 2:
            return None

        for idx in range(1, len(segs)):
            prev_seg = segs[idx - 1]
            curr_seg = segs[idx]
            eff = curr_seg.effective_transition_in
            if eff <= 0.0 or curr_seg.clip.transition_in == "none":
                continue
            ov_start = curr_seg.timeline_start
            ov_end = prev_seg.timeline_end
            if ov_start <= timeline_time <= ov_end and ov_end > ov_start:
                progress = max(0.0, min(1.0, (timeline_time - ov_start) / (ov_end - ov_start)))
                out_src = prev_seg.clip.in_point + max(0.0, timeline_time - prev_seg.timeline_start) * prev_seg.clip.speed
                in_src = curr_seg.clip.in_point + max(0.0, timeline_time - curr_seg.timeline_start) * curr_seg.clip.speed
                assert prev_seg.clip.out_point is not None and curr_seg.clip.out_point is not None
                out_src = max(prev_seg.clip.in_point, min(out_src, prev_seg.clip.out_point))
                in_src = max(curr_seg.clip.in_point, min(in_src, curr_seg.clip.out_point))
                return TransitionBlend(
                    outgoing_clip=prev_seg.clip,
                    outgoing_source_time_s=out_src,
                    incoming_clip=curr_seg.clip,
                    incoming_source_time_s=in_src,
                    transition=curr_seg.clip.transition_in,
                    progress=progress,
                )
        return None

    def map_source_utc_to_timeline(self, utc_timestamp: float) -> Optional[float]:
        """Project a telemetry UTC timestamp (accounting for telemetry_offset_s) onto timeline time."""
        # Video source UTC + telemetry_offset_s == telemetry UTC -> source UTC = telemetry UTC - offset
        target_video_utc = utc_timestamp - self.telemetry_offset_s
        for seg in self.segments():
            base_utc = seg.clip.media_info.creation_timestamp
            if base_utc is None:
                continue
            assert seg.clip.out_point is not None
            clip_utc_start = base_utc + seg.clip.in_point
            clip_utc_end = base_utc + seg.clip.out_point
            if clip_utc_start <= target_video_utc <= clip_utc_end:
                src_offset = target_video_utc - clip_utc_start
                return seg.timeline_start + (src_offset / seg.clip.speed)
        return None

    def project_highlights(self, series: Optional[TelemetrySeries]) -> List[TimelineHighlight]:
        """Project auto-detected FIT highlight markers onto timeline positions."""
        if series is None or not self.clips:
            return []
        highlights: List[TimelineHighlight] = []
        total = self.total_duration()
        for marker in series.detect_highlights():
            t = self.map_source_utc_to_timeline(marker.timestamp)
            if t is None:
                # Fallback to relative elapsed mapping if video lacks UTC timestamps
                if self.clips[0].media_info.creation_timestamp is None:
                    rel_t = marker.elapsed_s - self.telemetry_offset_s
                    if 0.0 <= rel_t <= total:
                        t = rel_t
            if t is not None and 0.0 <= t <= total:
                highlights.append(TimelineHighlight(timeline_time_s=t, marker=marker))
        highlights.sort(key=lambda h: h.timeline_time_s)
        return highlights

    def auto_sync_offset(self, series: TelemetrySeries) -> float:
        """Compute initial telemetry_offset_s aligning the first clip to the FIT series.

        When video and FIT clocks both carry accurate UTC timestamps, offset is 0.0.
        If video creation_time falls completely outside the FIT activity range, aligns
        first clip start to FIT start so gauges immediately show activity data.
        """
        if not self.clips:
            return 0.0
        first_clip = self.clips[0]
        base_utc = first_clip.media_info.creation_timestamp
        if base_utc is None:
            self.telemetry_offset_s = 0.0
            return 0.0

        clip_start_utc = base_utc + first_clip.in_point
        fit_start = series.start_timestamp
        fit_end = series.start_timestamp + series.duration_s

        if fit_start - 30.0 <= clip_start_utc <= fit_end + 30.0:
            # Already within the same UTC recording window
            self.telemetry_offset_s = 0.0
        else:
            # Camera clock likely uncalibrated (e.g. local vs UTC or wrong date): align starts
            self.telemetry_offset_s = fit_start - clip_start_utc

        return self.telemetry_offset_s

    def auto_align_pip(self, pip_media: MediaInfo) -> PipClip:
        """Create/align a PiP clip based on creation_time difference against clip 0."""
        offset_s = 0.0
        if self.clips:
            primary_ts = self.clips[0].media_info.creation_timestamp
            pip_ts = pip_media.creation_timestamp
            if primary_ts is not None and pip_ts is not None:
                delta = pip_ts - (primary_ts + self.clips[0].in_point)
                # Only apply UTC delta if within a reasonable 4-hour session window
                if abs(delta) <= 4 * 3600:
                    offset_s = delta / self.clips[0].speed
        self.pip_clip = PipClip(
            source_path=pip_media.path,
            media_info=pip_media,
            timeline_offset_s=offset_s,
        )
        return self.pip_clip

    def to_dict(self) -> dict:
        return {
            "clips": [c.to_dict() for c in self.clips],
            "pip_clip": self.pip_clip.to_dict() if self.pip_clip else None,
            "audio_track": self.audio_track.to_dict() if self.audio_track else None,
            "gopro_audio_volume": self.gopro_audio_volume,
            "telemetry_offset_s": self.telemetry_offset_s,
            "intro_outro": self.intro_outro.to_dict() if self.intro_outro else None,
        }

    @classmethod
    def from_dict(cls, data: dict) -> "Timeline":
        clips = [TimelineClip.from_dict(c) for c in data.get("clips") or []]
        pip_raw = data.get("pip_clip")
        pip = PipClip.from_dict(pip_raw) if pip_raw else None
        aud_raw = data.get("audio_track")
        audio = AudioTrack.from_dict(aud_raw) if aud_raw else None
        io_raw = data.get("intro_outro")
        intro_outro = IntroOutroSettings.from_dict(io_raw) if io_raw else IntroOutroSettings()
        return cls(
            clips=clips,
            pip_clip=pip,
            audio_track=audio,
            gopro_audio_volume=float(data.get("gopro_audio_volume", 1.0)),
            telemetry_offset_s=float(data.get("telemetry_offset_s", 0.0)),
            intro_outro=intro_outro,
        )
