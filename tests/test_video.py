import asyncio
import shutil
import subprocess

import pytest

from app.video_media import plan_intervals, prepare_video, probe, sample_times


@pytest.fixture(scope='module')
def real_clip(tmp_path_factory):
    if not shutil.which('ffmpeg') or not shutil.which('ffprobe'):
        pytest.skip('Native FFmpeg is not installed')
    path = tmp_path_factory.mktemp('video-fixture') / 'test.mp4'
    subprocess.run(['ffmpeg','-hide_banner','-v','error','-f','lavfi','-i',
        'testsrc2=size=160x90:rate=5:duration=15','-f','lavfi','-i','color=c=red:s=160x90:r=5:d=15',
        '-f','lavfi','-i','color=c=blue:s=160x90:r=5:d=15','-filter_complex',
        '[0:v][1:v][2:v]concat=n=3:v=1:a=0','-c:v','libx264','-pix_fmt','yuv420p','-y',str(path)],
        check=True, capture_output=True, timeout=30)
    return path


def test_native_scene_detection_samples_long_shots_and_cleans_files(settings, real_clip, tmp_path):
    async def run():
        directory=tmp_path/'frames';directory.mkdir()
        return await prepare_video(real_clip,directory,settings)
    info,cuts,intervals=asyncio.run(run())
    assert info.duration==45
    assert any(abs(t-15)<.3 for t in cuts) and any(abs(t-30)<.3 for t in cuts)
    assert intervals[0].start==0 and intervals[-1].end==45
    assert all(a.end==b.start for a,b in zip(intervals,intervals[1:]))
    assert all(1<=len(x.frames)<=settings.video_frames_per_segment for x in intervals)
    assert any(4 < f.time < 11 for f in intervals[0].frames)
    assert all(f.path.exists() for interval in intervals for f in interval.frames)


def test_no_cut_video_is_split_and_sampling_covers_entire_duration(settings):
    intervals=plan_intervals(600,[],20)
    assert len(intervals)==30 and intervals[0]==(0,20) and intervals[-1]==(580,600)
    for start,end in intervals:
        times=sample_times(start,end,[],settings)
        assert times[0]<start+1 and times[-1]>end-1
        assert max(b-a for a,b in zip(times,times[1:]))<=5
    assert len(sample_times(0,20,list(range(1,20)),settings))<=settings.video_frames_per_segment


def test_exact_ten_minute_file_is_accepted(settings,tmp_path):
    if not shutil.which('ffmpeg'):pytest.skip('Native FFmpeg not installed')
    path=tmp_path/'ten-minutes.mp4'
    subprocess.run(['ffmpeg','-hide_banner','-v','error','-f','lavfi','-i',
        'color=c=green:s=32x32:r=1:d=600','-c:v','libx264','-pix_fmt','yuv420p','-y',str(path)],
        check=True,capture_output=True,timeout=30)
    info=asyncio.run(probe(path,settings))
    assert info.duration==600


def test_dense_cuts_keep_regular_coverage(settings):
    times=sample_times(0,30,[i*.25 for i in range(1,32)],settings)
    assert len(times)<=8
    assert max(b-a for a,b in zip(times,times[1:]))<=5
