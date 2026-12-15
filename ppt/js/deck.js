/* ===========================================
   냥비서 발표 자료 — 슬라이드 진행 스크립트
   - 무대 확대·축소, 키보드/휠/터치 이동, 쪽 번호
   - 영상 슬라이드: 들어오면 처음부터 재생, 나가면 멈춤
   - 편집 모드: E 키 또는 왼쪽 위 모서리 → 글 고치기, Ctrl+S로 HTML 내려받기
   =========================================== */

class SlidePresentation {
    constructor() {
        this.slides = Array.from(document.querySelectorAll('.slide'));
        this.stage = document.getElementById('deckStage');
        this.progress = document.getElementById('progress');
        this.counter = document.getElementById('counter');
        this.current = 0;
        this.lastWheel = 0;

        this.fillPageNumbers();
        this.setupStageScale();
        this.setupVideos();
        this.setupKeyboard();
        this.setupWheel();
        this.setupTouch();
        this.setupNavButtons();
        this.setupChartTips();

        // 주소 끝 #5 처럼 쪽 번호가 있으면 그 쪽부터 연다
        const start = parseInt(location.hash.slice(1), 10);
        this.show(Number.isFinite(start) ? start - 1 : 0);
    }

    // 머리글의 .pg 칸에 "03 / 18" 형식 쪽 번호를 채운다
    fillPageNumbers() {
        const total = String(this.slides.length).padStart(2, '0');
        this.slides.forEach((slide, i) => {
            const pg = slide.querySelector('.pg');
            if (pg) pg.textContent = `${String(i + 1).padStart(2, '0')} / ${total}`;
        });
    }

    // 1920×1080 무대를 창 크기에 맞춰 통째로 확대·축소 (내용은 다시 배치하지 않음)
    setupStageScale() {
        const scale = () => {
            const k = Math.min(window.innerWidth / 1920, window.innerHeight / 1080);
            const x = (window.innerWidth - 1920 * k) / 2;
            const y = (window.innerHeight - 1080 * k) / 2;
            this.stage.style.transform = `translate(${x}px, ${y}px) scale(${k})`;
        };
        scale();
        window.addEventListener('resize', scale);
    }

    // 영상 파일이 없으면 안내 화면, 재생 버튼·클릭으로 재생/멈춤
    setupVideos() {
        this.slides.filter(s => s.classList.contains('video-slide')).forEach(slide => {
            const video = slide.querySelector('video');
            const markMissing = () => slide.classList.add('missing');
            video.addEventListener('error', markMissing);
            const source = video.querySelector('source');
            if (source) source.addEventListener('error', markMissing);

            const toggle = () => {
                if (editor.isActive) return;
                if (video.paused) this.playVideo(slide); else video.pause();
            };
            video.addEventListener('click', toggle);
            slide.querySelector('.play-btn').addEventListener('click', toggle);

            // 재생 위치 막대: 영상 진행에 맞춰 움직이고, 끌면 그 위치로 이동
            const seek = slide.querySelector('.video-seek input');
            if (!seek) return;
            const time = slide.querySelector('.video-seek .time');
            const fmt = (s) => `${Math.floor(s / 60)}:${String(Math.floor(s % 60)).padStart(2, '0')}`;
            // 챕터: data-chapters="초:이름,..." → 막대 위 이름표 (지금 구간은 강조)
            const box = slide.querySelector('.video-seek .chapters');
            const chapters = (slide.querySelector('.video-seek').dataset.chapters || '')
                .split(',').filter(Boolean).map(c => {
                    const [t, ...name] = c.split(':');
                    return { t: Number(t), name: name.join(':').trim() };
                });
            const drawChapters = () => {
                const d = video.duration;
                if (!d || !box || box.childElementCount) return;
                chapters.forEach(ch => {
                    const el = document.createElement('button');
                    el.className = 'chapter';
                    el.textContent = ch.name;
                    el.title = `${fmt(ch.t)} ${ch.name}`;
                    // 막대 손잡이 폭(28px)만큼 양 끝이 안쪽이라 같은 비율로 맞춘다
                    el.style.left = `calc(14px + (100% - 28px) * ${ch.t / d})`;
                    el.addEventListener('click', () => { video.currentTime = ch.t; el.blur(); });
                    box.appendChild(el);
                });
            };
            const update = () => {
                const d = video.duration || 0;
                if (d) seek.value = (video.currentTime / d) * 1000;
                seek.style.setProperty('--pct', `${seek.value / 10}%`);
                time.textContent = `${fmt(video.currentTime)} / ${fmt(d)}`;
                const now = chapters.filter(ch => ch.t <= video.currentTime).length - 1;
                if (box) [...box.children].forEach((el, i) => el.classList.toggle('on', i === now));
            };
            video.addEventListener('timeupdate', update);
            video.addEventListener('loadedmetadata', () => { drawChapters(); update(); });
            if (video.readyState >= 1) { drawChapters(); update(); }
            seek.addEventListener('input', () => {
                if (video.duration) video.currentTime = (seek.value / 1000) * video.duration;
                update();
            });
            // 끌고 난 뒤 포커스를 풀어 화살표 키가 막대 대신 슬라이드를 넘기게 한다
            seek.addEventListener('change', () => seek.blur());
        });
    }

    // 소리 있는 자동재생이 막히면 가운데 재생 버튼을 보여 준다
    playVideo(slide) {
        const video = slide.querySelector('video');
        if (slide.classList.contains('missing')) return;
        const p = video.play();
        if (p && p.catch) {
            p.then(() => slide.classList.remove('needs-play'))
             .catch(() => slide.classList.add('needs-play'));
        }
    }

    setupKeyboard() {
        document.addEventListener('keydown', (e) => {
            if (editor.isActive) return;
            const next = ['ArrowRight', 'ArrowDown', 'PageDown', ' ', 'Enter'];
            const prev = ['ArrowLeft', 'ArrowUp', 'PageUp', 'Backspace'];
            if (next.includes(e.key)) { e.preventDefault(); this.show(this.current + 1); }
            else if (prev.includes(e.key)) { e.preventDefault(); this.show(this.current - 1); }
            else if (e.key === 'Home') this.show(0);
            else if (e.key === 'End') this.show(this.slides.length - 1);
            else if (e.key === 'p' || e.key === 'P') {          // 영상 재생/멈춤
                const slide = this.slides[this.current];
                const video = slide.querySelector('video');
                if (video) { if (video.paused) this.playVideo(slide); else video.pause(); }
            }
            else if (e.key === 'f' || e.key === 'F') {          // 전체 화면
                if (!document.fullscreenElement) document.documentElement.requestFullscreen?.();
                else document.exitFullscreen?.();
            }
        });
    }

    // 휠 한 번에 한 장씩 (연속 스크롤로 여러 장 넘어가지 않도록 간격을 둔다)
    setupWheel() {
        window.addEventListener('wheel', (e) => {
            if (editor.isActive) return;
            const now = Date.now();
            if (now - this.lastWheel < 700 || Math.abs(e.deltaY) < 20) return;
            this.lastWheel = now;
            this.show(this.current + (e.deltaY > 0 ? 1 : -1));
        }, { passive: true });
    }

    setupTouch() {
        let x0 = null;
        window.addEventListener('touchstart', (e) => { x0 = e.touches[0].clientX; }, { passive: true });
        window.addEventListener('touchend', (e) => {
            if (x0 === null || editor.isActive) return;
            const dx = e.changedTouches[0].clientX - x0;
            if (Math.abs(dx) > 50) this.show(this.current + (dx < 0 ? 1 : -1));
            x0 = null;
        });
    }

    // 좌우 화살표 버튼 (누른 뒤 포커스를 풀어 Space 키가 버튼을 다시 누르지 않게 한다)
    setupNavButtons() {
        this.prevBtn = document.getElementById('prevBtn');
        this.nextBtn = document.getElementById('nextBtn');
        this.prevBtn.addEventListener('click', () => { this.show(this.current - 1); this.prevBtn.blur(); });
        this.nextBtn.addEventListener('click', () => { this.show(this.current + 1); this.nextBtn.blur(); });
    }

    // 평가 그래프 막대에 마우스를 올리면 설명을 띄운다
    setupChartTips() {
        document.querySelectorAll('.chart').forEach(chart => {
            const tip = chart.querySelector('.tip');
            chart.querySelectorAll('.bar-col').forEach(col => {
                col.addEventListener('mouseenter', () => {
                    tip.textContent = col.dataset.tip;
                    tip.style.left = `${col.offsetLeft + col.offsetWidth / 2}px`;
                    tip.style.top = '-10px';
                    tip.style.transform = 'translate(-50%, -100%)';
                    tip.classList.add('show');
                });
                col.addEventListener('mouseleave', () => tip.classList.remove('show'));
            });
        });
    }

    show(index) {
        const i = Math.max(0, Math.min(index, this.slides.length - 1));
        const prev = this.slides[this.current];
        if (prev && prev !== this.slides[i]) {
            const v = prev.querySelector('video');
            if (v) v.pause();
        }
        this.current = i;
        this.slides.forEach((s, n) => {
            s.classList.toggle('active', n === i);
            s.classList.toggle('visible', n === i);
        });

        // 영상 슬라이드에 들어오면 처음부터 재생
        const slide = this.slides[i];
        const video = slide.querySelector('video');
        if (video) {
            try { video.currentTime = 0; } catch (_) { /* 아직 불러오는 중 */ }
            this.playVideo(slide);
        }

        this.progress.style.width = `${((i + 1) / this.slides.length) * 100}%`;
        this.counter.textContent = `${i + 1} / ${this.slides.length}`;
        this.prevBtn.disabled = i === 0;
        this.nextBtn.disabled = i === this.slides.length - 1;
        history.replaceState(null, '', `#${i + 1}`);
    }
}

/* ===========================================
   편집 모드 — 발표 전 글자 수정용
   E 키 / 왼쪽 위 모서리 → 글 고치기 켜기·끄기
   Ctrl+S → 고친 내용을 index.html로 내려받기 (ppt/index.html에 덮어쓰면 반영)
   =========================================== */
const editor = {
    isActive: false,
    selector: 'h1, h2, h3, p, li, td, th, .label, .memo, .lead',

    toggle() {
        this.isActive = !this.isActive;
        document.body.classList.toggle('editing', this.isActive);
        document.getElementById('editToggle').classList.toggle('active', this.isActive);
        document.querySelectorAll(this.selector).forEach(el => {
            if (el.closest('.deck-stage')) el.contentEditable = this.isActive ? 'true' : 'false';
        });
    },

    download() {
        const wasActive = this.isActive;
        if (wasActive) this.toggle();
        const clone = document.documentElement.cloneNode(true);
        clone.querySelectorAll('.slide').forEach(s => s.classList.remove('active', 'visible', 'missing', 'needs-play'));
        clone.querySelectorAll('[contenteditable]').forEach(el => el.removeAttribute('contenteditable'));
        clone.querySelectorAll('.pg').forEach(el => { el.textContent = ''; });
        clone.querySelector('.deck-stage').removeAttribute('style');
        clone.querySelector('body').classList.remove('editing');
        const html = '<!DOCTYPE html>\n' + clone.outerHTML;
        const a = document.createElement('a');
        a.href = URL.createObjectURL(new Blob([html], { type: 'text/html' }));
        a.download = 'index.html';
        a.click();
        URL.revokeObjectURL(a.href);
        if (wasActive) this.toggle();
    }
};

const deck = new SlidePresentation();

// 처음 열 때 F11 전체 화면 안내를 4초간 보여 준다 (이미 전체 화면이면 생략)
(function showFullscreenToast() {
    const toast = document.getElementById('toast');
    const isFullscreen = document.fullscreenElement || window.innerHeight === screen.height;
    if (isFullscreen) return;
    const hide = () => toast.classList.remove('show');
    setTimeout(() => toast.classList.add('show'), 600);
    setTimeout(hide, 4600);
    document.addEventListener('fullscreenchange', hide);
    window.addEventListener('resize', () => { if (window.innerHeight === screen.height) hide(); });
})();

(function setupEditUi() {
    const toggleBtn = document.getElementById('editToggle');
    const hotzone = document.querySelector('.edit-hotzone');
    let hideTimeout = null;

    const hideLater = () => {
        hideTimeout = setTimeout(() => {
            if (!editor.isActive) toggleBtn.classList.remove('show');
        }, 400);
    };

    toggleBtn.addEventListener('click', () => editor.toggle());
    hotzone.addEventListener('click', () => editor.toggle());
    hotzone.addEventListener('mouseenter', () => { clearTimeout(hideTimeout); toggleBtn.classList.add('show'); });
    hotzone.addEventListener('mouseleave', hideLater);
    toggleBtn.addEventListener('mouseenter', () => clearTimeout(hideTimeout));
    toggleBtn.addEventListener('mouseleave', hideLater);

    document.addEventListener('keydown', (e) => {
        if ((e.key === 'e' || e.key === 'E') && !e.target.isContentEditable) {
            editor.toggle();
            if (editor.isActive) toggleBtn.classList.add('show');
        }
        if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 's') {
            e.preventDefault();
            editor.download();
        }
    });
})();
