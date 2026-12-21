// Called locally for the document and its player frames. No page-to-native API.
(command => {
    const media = [...document.querySelectorAll("video,audio")].filter(
        m => m.readyState >= 1 && (m.currentSrc || m.srcObject));
    const area = m => m.clientWidth * m.clientHeight;
    const score = m => (m.paused ? 0 : 1e8) + area(m);
    const v = media.sort((a, b) => score(b) - score(a))[0];
    if (!v) return null;
    const live = !Number.isFinite(v.duration);
    if (command) {
        if (!live && Math.abs(command.at - v.currentTime) > 0.18)
            v.currentTime = Math.min(v.duration, command.at);
        if (v.playbackRate !== command.rate) v.playbackRate = command.rate;
        if (command.playing && v.paused) v.play().catch(() => {});
        if (!command.playing && !v.paused) v.pause();
    }
    return {at: v.currentTime, duration: live ? 0 : v.duration, playing: !v.paused && !v.ended,
            rate: v.playbackRate, score: score(v), seeking: v.seeking,
            waiting: !v.paused && v.readyState < 3};
})(__PLAYBACK__)
