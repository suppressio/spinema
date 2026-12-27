🌐 **English** | [Italiano](RESEARCH.it.md)

# Research: Blu-ray playlists, title selection, FUSE adapter, Windows and macOS ports

> Research notes, collected on 2026-10-10 and 2026-10-13 while building title selection for multi-episode Blu-rays. Facts on the Blu-ray playlist format and on how other tools pick titles, each with its source; the format itself is not public, so these come from reverse-engineered documentation, source code and forums. The *Summary* is the short version, the sections after it hold the full findings. Code that relies on a finding cites this file (e.g. `src/sources.py`, Q4). The last three sections are separate topics with their own sources: *FUSE adapter*, measured on 2026-11-03, *Windows port*, collected on 2026-11-20/21, with the virus scan at open added on 2026-11-26, and *macOS port*, collected on 2026-12-13 (desk research only).

## Summary

The Blu-ray MPLS format contains no field that classifies a playlist as a movie, episode, play-all, or language variant. The `AppInfoPlayList` block exposes only operational flags — sequential/random playback mode, user-operation restrictions, audio-mix permissions, and a single 3D stereo bit — with content-type classification left entirely to heuristic inference by consuming tools. libbluray, MakeMKV, and HandBrake each implement their own structural filtering pipeline based on PlayItem clip identity, total duration, and chapter counts; none exposes a guaranteed "episode" signal. For code that needs to detect episodes on a BD disc, the most reliable structural proxy is the segment map (PlayItem clip list), used in combination with duration thresholds and chapter counts, and anchored to the authoritative title table in `MovieObject.bdmv`. Java-driven play-all playlists and single-segment all-episodes discs remain opaque to static MPLS inspection.

### The MPLS binary format carries operational flags only

An MPLS file begins with a 4-byte ASCII magic value `MPLS`, a 4-byte version string (typically `0200`), and three 32-bit big-endian offsets to the PlayList, PlayListMark, and optional ExtensionData sections — all integers are big-endian throughout ([Wikibooks User:Bdinfo/mpls](https://en.wikibooks.org/wiki/User:Bdinfo/mpls)). The `AppInfoPlayList` block, at offset `0x28`, is almost always 14 bytes long and contains three fields that matter to detection code: a **`playback_type` byte** (`1` = sequential, `2` = random, `3` = shuffle), a 2-byte `playback_count` used only in random/shuffle mode, and a `miscellaneous_flags` byte whose bits cover `random_access_flag`, `audio_mix_flag`, `lossless_bypass_flag`, and, since a LAV libbluray patch, `mvc_base_view_r_flag` (the MVC stereo base-view orientation for 3D discs) ([LAV libbluray commit](https://gitea.1f0.de/LAV/libbluray/commit/768d9c6add9b7e42651e31be055539c4ecdd8ba2)). There is no `content_type`, `playlist_type`, or `application_type` field at the playlist level; the spec is not publicly available and this gap in the reverse-engineered documentation is confirmed by every open-source parser ([docs.rs mpls crate](https://docs.rs/mpls/latest/mpls)).

Content-type information does exist at the clip level, not the playlist level. Each CLPI (ClipInfo) file carries a `clip_stream_type` byte and an **`application_type` byte** in its `ClipInfo` block; `application_type` values 1–7 distinguish main-path transport streams from sub-path streams such as menus, slide shows, and text subtitles, with value 1 identifying a movie's main-path clip and value 6 identifying a sub-path text-subtitle clip ([libbluray clpi_data.h](https://git.stg.centos.org/source-git/libbluray/blob/4331df799a6453407bd4175499c11617e982cee7/f/src/libbluray/bdnav/clpi_data.h)). Critically, `application_type = 1` applies equally to a movie, a TV episode, and a bonus featurette — the distinction between those three categories does not exist anywhere in the standard binary structures. All classification is post-hoc inference.

The `PlayListMark` section adds chapter information: each 14-byte entry holds a `mark_type` (`1` = Entry Mark / chapter, `2` = Link Point), a PlayItem ID, a timestamp in **45000ths of a second**, an elementary-stream PID (usually `0xFFFF`), and a duration (`0` = no fixed duration) ([Wikibooks User:Bdinfo/mpls](https://en.wikibooks.org/wiki/User:Bdinfo/mpls)). Chapter count and chapter timestamps are therefore readable directly from MPLS without touching the M2TS clips.

### Structural signals that proxy for content type

Because no spec enum exists, every tool in the ecosystem falls back to four structural proxies: **segment map** (the ordered list of M2TS clip filenames referenced by a playlist's PlayItems), **total duration**, **PlayItem count**, and **chapter count**.

The segment map is the most discriminating signal. A single-episode playlist references exactly one or two clips; a play-all playlist for a five-episode disc lists all five episode clips in order — a segment map of `"1,2,3,4,5"` versus `"2"` identifies the two playlist types unambiguously when the disc is well-authored ([MakeMKV forum, segment map explanation](https://forum.makemkv.com/forum/viewtopic.php?p=53072)). Because episode M2TS clips are not always numbered by episode order (Westworld Season 1 disc: playlist 105 precedes 107 precedes 103), the play-all playlist is also the only reliable way to determine episode sequence from the disc structure alone ([MKVToolNix forum](https://help.mkvtoolnix.download/t/segment-map-for-tv-series/1513)). When the play-all playlist is identified, the order of its PlayItems directly encodes the correct episode sequence.

Language variants add a wrinkle. Disney discs use the `00800`-series MPLS range for per-language variants: `00800.mpls` is English, `00801.mpls` Spanish, `00802.mpls` French, each sharing most clips but substituting a small set of localized clip IDs for opening titles and credits ([MakeMKV forum, Rogue One thread](https://forum.makemkv.com/forum/viewtopic.php?p=55134)). This is a studio convention — the `00800`+ range carries no special meaning in the spec — and its extent varies by studio. The authoritative source for playlist-to-title mapping is `MovieObject.bdmv`, which contains the actual playback commands (`"play playlist XYZ"`), with `index.bdmv` mapping disc title numbers to movie objects ([MKVToolNix forum, mbunkus reply](https://help.mkvtoolnix.download/t/segment-map-for-tv-series/1513)). For a correct determination of the "real" playlist in any given disc, parsing `MovieObject.bdmv` is both more reliable and more principled than guessing by MPLS number range.

### libbluray's filtering pipeline: what TITLES_RELEVANT actually does

libbluray's public API exposes three filter flags for `bd_get_titles()`: **`TITLES_ALL = 0`**, **`TITLES_FILTER_DUP_TITLE = 0x01`**, and **`TITLES_FILTER_DUP_CLIP = 0x02`**; `TITLES_RELEVANT = 0x03` is their bitwise OR ([libbluray bluray.h](https://videolan.videolan.me/libbluray/bluray_8h_source.html)). The third argument, `min_title_length`, provides a duration floor in seconds. The logic runs in `navigation.c`, not in the MPLS parser.

`_filter_dup()` does a structural comparison: it compares `list_count` (PlayItem count) and, for each PlayItem, the clip filename plus `in_time` and `out_time`. If all fields match, the second playlist is dropped as a duplicate ([libbluray-devel mailing list, 2014](https://mailman.videolan.org/pipermail/libbluray-devel/2014-May/001457.html)). A 2014 HandBrake-proposed patch extended this comparison to also check per-stream attributes (stream type, coding type, PID, language code, and stream counts per play item); this stricter comparison would treat alternate-language variants as duplicates, whereas the baseline comparison preserves them because different audio PIDs make the per-clip structures differ. Whether this patch was merged into upstream libbluray or lives only in downstream forks (Nixpkgs, LAV) is unconfirmed.

`_filter_repeats()` / `_find_repeats()` target a different pattern: **a single playlist that references the same clip with identical in/out times across multiple PlayItems** — a structure typical of menu loops or anti-ripping decoys rather than genuine content. The exact repeat threshold was not recovered from available sources. A 2019 libbluray commit added HEVC codec preference as a tiebreaker in main-title selection ([libbluray commit history](https://code.videolan.org/videolan/libbluray)).

The consequence for play-all detection is counterintuitive: `TITLES_FILTER_DUP_CLIP` may *remove* the play-all playlist or the individual episode playlists depending on filesystem processing order, because both sets reference the same underlying M2TS clips. libbluray has no API to say "this is a play-all"; the effect is structural elimination rather than semantic classification. FFmpeg's `bluray.c` calls `bd_get_titles(bd, TITLES_RELEVANT, 180)` and then picks the **longest duration** title ([FFmpeg bluray.c, camenduru mirror](https://huggingface.co/camenduru/ffmpeg-cuda/blob/main/libavformat/bluray.c)) — a heuristic that works for movies but silently fails on TV series discs where multiple episodes have equal durations.

### MakeMKV and HandBrake: distinct strategies on the same foundation

MakeMKV is closed source in its binary analysis layer. Its visible behavior shows a segment-map identity check similar to libbluray's `_filter_dup`: when two playlists reference the same ordered sequence of M2TS clips, MakeMKV logs `"title 6 is the same as title 7, and was therefore skipped"` ([MakeMKV forum](https://forum.makemkv.com/forum/viewtopic.php?p=52406)). For discs with **Java playlist obfuscation**, MakeMKV uses a bundled Java Runtime to execute the disc's BD-J code and tag the identified main feature with **`(FPL_MainFeature)`** in its title list ([MakeMKV forum](https://forum.makemkv.com/forum/viewtopic.php?p=95219)); version 1.16.4 (2021) brought "much better support for discs with Java playlist obfuscation" ([VideoHelp MakeMKV version history](https://videohelp.com/software/MakeMKV/version-history)). Without Java, MakeMKV presents all playlists that pass its structural filter and relies on the user to match durations and segment maps to episode identities.

HandBrake uses libbluray directly via `libhb/bd.c`. It **always** passes `TITLES_FILTER_DUP_CLIP` and adds `TITLES_FILTER_DUP_TITLE` unless the user sets `--keep-duplicate-titles` (added in HandBrake 1.9.0, [PR #5985](https://github.com/HandBrake/HandBrake/pull/5985)). It passes `min_title_length = 0`, meaning even sub-second playlists pass the duration floor. After scanning, it **sorts titles by MPLS number** (`title_info_compare_mpls` comparator), so title index 0 always corresponds to the lowest-numbered `.mpls` file, not the longest. `hb_bd_main_feature()` selects a main-feature candidate using the **70% duration rule**: any title whose duration is ≥ 70% of the longest title is a candidate; within candidates, ties break on video format rank (preferring HEVC/higher-quality codecs), then duration, then chapter count ([HandBrake libhb/bd.c](https://github.com/HandBrake/HandBrake/blob/master/libhb/bd.c)). HandBrake performs no episode-specific detection; the main-feature heuristic will naturally select a play-all playlist as the default encode target on a TV series disc, since it is usually the longest title.

### Known edge cases that break every heuristic

Five structural patterns defeat straightforward segment-map or duration approaches in documented real-world discs.

**Fake/decoy playlists** are the most common anti-ripping technique. Titles like *John Wick* contain 300+ near-identical MPLS files pointing to the same M2TS clips in different permutations ([MakeMKV forum](https://forum.makemkv.com/forum/viewtopic.php?p=173579)); libbluray's `_filter_dup` removes clip-identical permutations but cannot remove permutations that differ by even one in/out time boundary. MakeMKV's Java FPL detection is required to navigate these discs correctly.

**Single-segment all-episodes discs** encode all episodes into one long M2TS clip, relying on chapter markers for episode boundaries. *Adventure Time* Australian Season 7 exhibits this pattern; *Rick and Morty* Season 1 title 11 was documented as "a combination of all episodes in 1 large file" ([MakeMKV forum](https://forum.makemkv.com/forum/viewtopic.php?p=56602)). A segment-count heuristic reports `1` for both a single-episode playlist and this type of play-all; only duration (much longer than a single episode) combined with a high chapter count distinguishes them.

**BD-J Java play-all playlists** have no corresponding MPLS structure at all. The "Play All" functionality is implemented in Java code that sequences individual episode playlists at runtime; tools that cannot execute BD-J (most Linux-based tools) have no way to detect or represent this pattern from static file inspection alone ([MakeMKV forum](https://forum.makemkv.com/forum/viewtopic.php?p=53072)).

**Duration-identical multi-variant episodes** defeat duration-based filtering. *Band of Brothers* Blu-ray disc 3 has four titles at exactly 1:07:20 and four more at exactly 55:42; the four variants of each episode are distinguished by "hidden tracks" (alternate audio or angle tracks) rather than duration ([VideoHelp forum](https://forum.videohelp.com/threads/350950-Which-Title)). A duration-only heuristic cannot choose among them.

**False-positive duplicate filtering** causes missed episodes. A *Transformers Prime* Season 1 Disc 3 user confirmed one episode was skipped by MakeMKV's duplicate filter ([MakeMKV forum](https://forum.makemkv.com/forum/viewtopic.php?p=63515)); *South Park* Season 15 Disc 2 consistently fails to surface episode 4 across multiple MakeMKV versions ([MakeMKV forum](https://forum.makemkv.com/forum/viewtopic.php?p=63510)). These failures demonstrate that `TITLES_FILTER_DUP_CLIP` can collapse genuinely distinct episode playlists when their clip structures happen to overlap.

### Conclusion

The practical design for robust BD episode detection code follows from this evidence. **Layer three signals in order of reliability:** first, compare PlayItem clip lists (segment maps) to identify multi-clip playlists as play-all candidates and single-clip playlists as episode candidates; second, apply a duration floor calibrated to expected episode length (the community-validated default from `bluback` is 900 seconds, appropriate for drama; anime needs ~1200 seconds); third, use chapter count as a tiebreaker to distinguish single-segment play-all playlists from genuine single-episode playlists with few chapters. For episode ordering, extract the PlayItem sequence from the play-all playlist rather than trusting MPLS file numbers, which are unordered by spec and author convention.

Two categories of disc will always require either BD-J execution or manual intervention: Java-driven play-all playlists and deeply obfuscated fake-playlist discs. For automated pipelines, logging the full title list with segment maps and flagging any disc where the filtered title count diverges sharply from the expected episode count is the most practical safeguard — signaling that the disc needs special handling without silently producing wrong output.

## Blu-ray MPLS Playlist Structure

### Q1: What fields does a Blu-ray MPLS file contain? Is there a "playlist type" or "application type" field that distinguishes main movie / episode / play-all / menu?

#### Takeaway
There is no `playlist_type` or `application_type` field in the MPLS AppInfoPlayList block that classifies content as "main movie", "episode", or "play-all". The only mode flag is `playback_type` (1=sequential, 2=random, 3=shuffle), which describes playback order, not content semantics.

#### Cited Findings
- MPLS file header layout: 4-byte ASCII magic "MPLS", 4-byte version (usually "0200"), followed by 32-bit big-endian offsets to the PlayList section, PlayListMark section, and ExtensionData section (zero offset means absent). All multi-byte integers are big-endian. — [Wikibooks User:Bdinfo/mpls](https://en.wikibooks.org/wiki/User:Bdinfo/mpls)
- The AppInfoPlayList block length field at offset $28–$2B is almost always 0x0000000E (14 bytes). — [Wikibooks User:Bdinfo/mpls](https://en.wikibooks.org/wiki/User:Bdinfo/mpls)
- AppInfoPlayList fields at documented offsets: `playback_type` (1 byte at $2D: 1=Standard/Sequential, 2=Random, 3=Shuffle), `playback_count` (2 bytes at $2E–$2F, used only in random/shuffle mode), `UO_mask_table` (8 bytes at $30–$37, user-operation restrictions, internal layout not publicly documented), `miscellaneous_flags` (1 byte at $38: bit 7 = random_access_flag, bit 6 = audio_mix_flag, bit 5 = lossless_bypass_flag). — [Wikibooks User:Bdinfo/mpls](https://en.wikibooks.org/wiki/User:Bdinfo/mpls); confirmed by [libbluray mpls_data.h via centos mirror](https://git.stg.centos.org/source-git/libbluray/blob/c8/f/src/libbluray/bdnav/mpls_data.h)
- The libbluray struct for AppInfoPlayList is named `MPLS_AI` and adds a `mvc_base_view_r_flag` bit (MVC stereo base-view right flag) that occupies what the Wikibooks table marks as reserved bit 4; adding this bit reduced the trailing reserved skip from 13 bits to 12. — [LAV libbluray commit "Export the MPLS MVC_Base_View_R_flag"](https://gitea.1f0.de/LAV/libbluray/commit/768d9c6add9b7e42651e31be055539c4ecdd8ba2)
- PlayListMark section: each 14-byte mark entry contains a reserved byte, a `mark_type` (1=Entry Mark / chapter, 2=Link Point), a `PlayItem ID` (2 bytes), a `time_stamp` (4 bytes in 45000ths of a second), an `entry_ESPID` (2 bytes, usually 0xFFFF), and a `duration` (4 bytes, 0 = no fixed duration). — [Wikibooks User:Bdinfo/mpls](https://en.wikibooks.org/wiki/User:Bdinfo/mpls)
- There is no field in MPLS that identifies content as "main movie", "episode", or "play-all". The MPLS format is not officially published; parsers depend on third-party specs including the lw/BluRay repository and the Wikibooks bdinfo/mpls page. — [docs.rs mpls crate](https://docs.rs/mpls/latest/mpls)

#### Inferences
- Content-type classification (main movie vs. episode vs. bonus) is inferred heuristically by applications from duration, PlayItem count, clip names, and the index.bdmv title table — not from a spec-defined enum in the MPLS file itself.

#### Gaps
- The UO_mask_table internal bit layout is not publicly documented in any source found; the Wikibooks page leaves it as "Description pending."
- The complete `MPLS_AI` struct from the current upstream libbluray `mpls_data.h` could not be retrieved (git.stg.centos.org and code.videolan.org both returned 404 or access denied).

---

### Q2: What is the BDMV AppInfoPlayList structure? Does it carry a playlist_type or similar enum?

#### Takeaway
The `AppInfoPlayList` (struct `MPLS_AI` in libbluray) carries only operational flags — playback mode, UO restrictions, audio mixing permissions, and one 3D flag — with no enum that semantically classifies playlist content.

#### Cited Findings
- `MPLS_AI` fields confirmed in libbluray source: `random_access_flag` (1 bit), `audio_mix_flag` (1 bit), `lossless_bypass_flag` (1 bit), `mvc_base_view_r_flag` (1 bit). These are the only named flags beyond the playback_type byte and UO mask. — [LAV libbluray commit](https://gitea.1f0.de/LAV/libbluray/commit/768d9c6add9b7e42651e31be055539c4ecdd8ba2)
- `BLURAY_TITLE_INFO` (the public libbluray API struct) exposes: `idx` (title index), `playlist` (playlist number), `duration`, `clip_count`, `angle_count`, `chapter_count`, `mark_count`, `clips`, `chapters`, `marks`, `mvc_base_view_r_flag`, `sdr_conversion_notification_flag`. No `playlist_type` or `content_type` field is present. — [libbluray bluray.h doxygen source](https://videolan.videolan.me/libbluray/bluray_8h_source.html)
- The `BLURAY_TITLE` struct (referenced from `BLURAY_DISC_INFO`) has a `bdj` flag (1 if BD-J Java title) and a `hidden` flag (1 if not to be shown in UI). These are the only per-title classification flags exposed publicly. — [BLURAY_DISC_INFO doxygen](https://videolan.videolan.me/libbluray/structBLURAY__DISC__INFO.html)
- The CLPI (`ClipInfo`) file has a `clip_stream_type` byte and an `application_type` byte in the ClipInfo block. The `application_type` values 1–7 distinguish main-path transport streams from sub-path streams (for text subtitles, menus, slide shows, etc.). These are clip-level attributes, not playlist-level. — [Web search result citing libbluray clpi_dump.c](https://git.stg.centos.org/source-git/libbluray/blob/c8/f/src/devtools/clpi_dump.c)

#### Inferences
- The fact that `application_type` is at the CLPI (clip) level, not MPLS (playlist) level, means a single playlist can reference clips of different types (e.g., a main-path video clip plus a sub-path text-subtitle clip).

#### Gaps
- The exact numeric values and string labels for CLPI `application_type` (the 1–7 table) could not be retrieved because the clpi_dump.c source returned 404 on every attempt. The values are known to exist from search result snippets but could not be verified.

---

### Q3: Are playlist numbers (00xxx vs 01xxx vs 0xxxx) assigned by convention, or is there a spec? Do higher playlist numbers mean alternate audio/subtitle configs?

#### Takeaway
Playlist numbers are assigned by disc authors with no spec-mandated scheme. Common patterns exist (Disney uses 00800+ for language variants) but are studio conventions, not part of the BDMV specification.

#### Cited Findings
- MPLS files are named with a five-digit zero-padded number and stored in `BDMV/PLAYLIST/`. There is no specification that mandates which number carries the main feature. — [fileinfo.com .MPLS extension](https://fileinfo.com/extension/mpls)
- 00001.mpls is often the first candidate to check but is not always the main movie. On the Angry Birds 2 disc, 00001 was shorter (1:28:43) than the other candidate playlists at 1:36:47, making it the wrong choice. — [MakeMKV forum](https://forum.makemkv.com/forum/viewtopic.php?p=80956)
- A practical heuristic is to open `index.bdmv` in a player and note which playlist it opens; "99% of the time, this is the correct playlist." — [MakeMKV forum](https://forum.makemkv.com/forum/viewtopic.php?p=80956) (community claim, not spec)
- Disney discs use 00800+ playlists for language variants. On a Rogue One disc, 00800 is the English version, 00801 is Spanish, 00802 is French. Each variant shares most clips but swaps in a small set of localized clip IDs. — [MakeMKV forum](https://forum.makemkv.com/forum/viewtopic.php?p=55134); [MakeMKV forum](https://forum.makemkv.com/forum/viewtopic.php?p=55723)
- Lionsgate discs are sometimes described as using playlist obfuscation with many near-identical playlists. Suggested candidates to check are 00800, 00801, and 00001. — [MakeMKV forum](https://forum.makemkv.com/forum/viewtopic.php?p=142684) (community observation)
- The true playlist-to-title mapping is encoded in `MovieObject.bdmv`, which contains playback commands such as "play playlist number XYZ". `index.bdmv` maps title numbers to movie objects. — [MKVToolNix forum, mbunkus reply](https://help.mkvtoolnix.download/t/segment-map-for-tv-series/1513)
- MakeMKV will sometimes report "Title 00801.mpls is equal to title 00800.mpls and was skipped", indicating it detects the language-variant duplicates via the TITLES_FILTER_DUP_CLIP logic. — [MakeMKV forum](https://forum.makemkv.com/forum/viewtopic.php?p=138401)

#### Inferences
- The 00800 series being used for language variants by Disney may reflect an internal authoring convention adopted across Disney/Marvel/Pixar discs rather than a widely-followed industry standard.

#### Gaps
- No spec or BDA guidance document was found that assigns meaning to playlist number ranges. The only authoritative source for a disc's playlist assignments is `MovieObject.bdmv` / `index.bdmv`.

---

### Q4: How does a "play all" playlist typically differ structurally from a single-episode playlist (number of PlayItems, clip names, duration)?

#### Takeaway
A "play-all" playlist chains multiple episode clips as consecutive PlayItems, while a single-episode playlist typically has one PlayItem referencing one M2TS clip. The structural difference is PlayItem count and total duration.

#### Cited Findings
- A "PLAY ALL" playlist (.mpls) on a TV series disc produces a single title with all episodes playing sequentially; chapters for every episode should be embedded inside it. — [MakeMKV forum](https://forum.makemkv.com/forum/viewtopic.php?p=123032)
- Single-episode playlists on a typical TV-series disc have a segment map of one clip ("2" means episode 2's clip = 00002.m2ts). A play-all playlist's segment map lists all episode clips in order ("1,2,3,4,5" for five episodes). This is how tools like MakeMKV display the distinction. — [MakeMKV forum](https://forum.makemkv.com/forum/viewtopic.php?p=123405)
- Clip numbers in the segment map don't always run sequentially by episode order. A "PLAY ALL" playlist helps reveal the correct episode order, since the per-episode playlists alone may not make the order obvious. — [MakeMKV forum](https://forum.makemkv.com/forum/viewtopic.php?p=123405)
- On a Westworld Season 1 disc, playlist 105 came before 107, which came before 103 — confirming that MPLS numbers do not correspond to episode order. — [MKVToolNix forum](https://help.mkvtoolnix.download/t/segment-map-for-tv-series/1513)
- Some discs place all episodes into one clip with chapter markers between them (no separate per-episode playlists). Others rely on Java code for play-all behaviour, which tools like MakeMKV cannot see directly. — [MakeMKV forum](https://forum.makemkv.com/forum/viewtopic.php?p=123405)
- Blu-ray playlists allow cross-referencing clips without duplicating data (unlike DVD), so a play-all playlist reuses the same M2TS files already referenced by the per-episode playlists. — [MakeMKV forum](https://forum.makemkv.com/forum/viewtopic.php?p=144217)

#### Inferences
- Because there is no content-type field in MPLS, the only reliable way to distinguish a play-all playlist from a single-episode playlist programmatically is: (a) compare PlayItem count, (b) compare total duration against known episode length, or (c) cross-reference with `MovieObject.bdmv` to see how `index.bdmv` labels the title.

#### Gaps
- No source confirmed the exact MPLS PlayItem structure (fields: clip filename, in_time, out_time, still_mode) from the spec text; this is known from libbluray source code but the raw source could not be retrieved in this session.

---

### Q5: Does the CLPI (clip info) file have any flag that identifies content type?

#### Takeaway
CLPI has a `clip_stream_type` byte and an `application_type` byte in its ClipInfo block. The `application_type` values (1–7) distinguish main-path movie clips from sub-path streams (menus, text subtitles, etc.), but these are per-clip flags, not per-playlist.

#### Cited Findings
- The libbluray `CLPI_CLIP_INFO` struct holds both `clip_stream_type` and `application_type` as 8-bit unsigned integers. The `clpi_dump.c` tool prints both, looking up `application_type` in a named table. — [libbluray clpi_data.h (centos mirror)](https://git.stg.centos.org/source-git/libbluray/blob/4331df799a6453407bd4175499c11617e982cee7/f/src/libbluray/bdnav/clpi_data.h)
- `application_type` values 1–7 label clips as main-path or sub-path transport streams, covering movie main path, slide show, menu, and text subtitles among others. Value 1 is the main transport stream for a movie's main path; value 6 is a sub transport stream for text subtitles. — [web search result summarizing clpi_dump.c](https://git.stg.centos.org/source-git/libbluray/blob/c8/f/src/devtools/clpi_dump.c)
- The ClipInfo parser in `clpi_parse.c` reads `clip_stream_type` and `application_type` as consecutive 8-bit values, followed by 31 reserved bits and an ATC delta flag. — [libbluray clpi_data.h via centos mirror (search result snippet)](https://git.stg.centos.org/source-git/libbluray/blob/4331df799a6453407bd4175499c11617e982cee7/f/src/libbluray/bdnav/clpi_data.h)
- CLPI `program_info` holds the number of program sequences, each sequence's starting address, and the PIDs of transport packets. Each program stream entry has: `pid`, `coding_type`, `format`, `rate`, `aspect`, `oc_flag`, `char_code`, `lang`. — [libbluray clpi_data.h (centos mirror)](https://git.stg.centos.org/source-git/libbluray/blob/4331df799a6453407bd4175499c11617e982cee7/f/src/libbluray/bdnav/clpi_data.h)

#### Inferences
- A clip with `application_type` = 1 (main path, movie) is the only CLPI-level indicator that a clip is "main content". But this still doesn't distinguish whether that clip is a movie, a TV episode, or a bonus feature — all would use `application_type` = 1.

#### Gaps
- The exact integer values for each `application_type` label (the full lookup table from `clpi_dump.c`) could not be directly verified because the source file returned 404 repeatedly. Only values 1 (main path movie) and 6 (sub path text subtitle) were mentioned in search snippets.

---

### Q6: Are there public sources for the Blu-ray spec or well-documented reverse-engineering references?

#### Takeaway
The BDA spec is not publicly available. The best public sources are the Wikibooks User:Bdinfo/mpls page, the libbluray source code (VideoLAN GitLab), and the lw/BluRay repository referenced by Rust/Python MPLS parsers.

#### Cited Findings
- The official Blu-ray Disc Association (BDA) specification (BD-ROM Part 3) is not publicly published; access requires BDA membership. — [docs.rs mpls crate](https://docs.rs/mpls/latest/mpls)
- The primary reverse-engineering reference is the Wikibooks page at [https://en.wikibooks.org/wiki/User:Bdinfo/mpls](https://en.wikibooks.org/wiki/User:Bdinfo/mpls), which covers the MPLS header and AppInfoPlayList byte offsets.
- libbluray (the main open-source implementation) is hosted at [code.videolan.org/videolan/libbluray](https://code.videolan.org/videolan/libbluray). Relevant source files: `src/libbluray/bdnav/mpls_parse.c`, `src/libbluray/bdnav/mpls_data.h`, `src/libbluray/bdnav/navigation.c`, `src/libbluray/bdnav/clpi_data.h`, `src/libbluray/bdnav/clpi_parse.c`, `src/libbluray/bluray.h`. Public API doxygen docs are at [videolan.videolan.me/libbluray/](https://videolan.videolan.me/libbluray/bluray_8h_source.html).
- The Rust `mpls` crate (docs.rs/mpls) and Python `pyparsebluray` (pypi.org/project/pyparsebluray) both cite the "lw/BluRay MPLS wiki" as a primary source; this is a separate GitHub repository (not found directly in this session). — [docs.rs mpls](https://docs.rs/mpls/latest/mpls); [pypi pyparsebluray](https://pypi.org/project/pyparsebluray/0.1.2)
- BDedit is a GUI tool that can open and display `index.bdmv`, `MovieObject.bdmv`, `.mpls`, `.clpi`, and `.bdjo` files, useful for inspecting real disc structures. — [Scribd BDedit doc](https://www.scribd.com/document/952826306/BDedit)
- VideoHelp forum and Doom9 forum (doom9.org) are community references, but the Doom9 forum was unreachable in this session (connection refused).

#### Gaps
- The lw/BluRay GitHub repository URL was not confirmed (several parsers reference it but no direct URL was retrieved).
- The Doom9 wiki and forum were unreachable during this research session.

---

### Q7: What does libbluray's TITLES_RELEVANT flag do exactly? What criteria does it use to filter titles?

#### Takeaway
`TITLES_RELEVANT` (= 0x03) is a bitwise OR of `TITLES_FILTER_DUP_TITLE` (0x01) and `TITLES_FILTER_DUP_CLIP` (0x02). It instructs `bd_get_titles()` to remove playlists that are structural duplicates of others and playlists with excessively repeated clip segments. The filtering happens in `navigation.c`, not in the MPLS parser itself.

#### Cited Findings
- Macro definitions in `bluray.h`: `TITLES_ALL = 0`, `TITLES_FILTER_DUP_TITLE = 0x01`, `TITLES_FILTER_DUP_CLIP = 0x02`, `TITLES_RELEVANT = 0x03`. — [libbluray bluray.h doxygen source](https://videolan.videolan.me/libbluray/bluray_8h_source.html)
- `_filter_dup` in `navigation.c` checks whether a candidate playlist is a structural duplicate of any playlist already in the accepted list. The baseline check compares `list_count` (number of PlayItems) and per-item `in_time` / `out_time`. — [libbluray navigation.c centos mirror](https://git.stg.centos.org/source-git/libbluray/raw/4331df799a6453407bd4175499c11617e982cee7/f/src/libbluray/bdnav/navigation.c)
- A 2014 Handbrake patch proposed extending `_filter_dup` to also compare the stream table: counts of video, audio, PG, IG, secondary audio, and secondary video streams, then per-stream attributes (stream_type, coding_type, pid, subpath_id, subclip_id, format, rate, char_code, lang). A new `_stream_cmp` helper implements the per-stream comparison. — [libbluray-devel mailing list 2014-May](https://mailman.videolan.org/pipermail/libbluray-devel/2014-May/001457.html)
- `_find_repeats` counts how many PlayItems in a playlist reference the same clip with identical in_time and out_time as a given item. `_filter_repeats` rejects a playlist when any item's repeat count exceeds the configured threshold. — [libbluray navigation.c via search result snippet](https://git.stg.centos.org/source-git/libbluray/raw/4331df799a6453407bd4175499c11617e982cee7/f/src/libbluray/bdnav/navigation.c)
- The repeat-filter logic was copied from `mpls_dump.c` in a 2010 commit titled "filter out titles with repeating clips." — [web search result citing libbluray commit history](https://code.videolan.org/videolan/libbluray/-/blob/7cd4a904ee2589586e6dc3d57944a3377e093310/src/libbdnav/navigation.c)
- mpv's `stream_bluray.c` calls `bd_get_titles(bd, TITLES_RELEVANT, angle)` when enumerating available titles. — [mpv stream_bluray.c (tjdev mirror)](https://git.tjdev.de/mirror/mpv/src/commit/408b7eecee2283a6e373cff03bb3156bd721632f/stream/stream_bluray.c)
- The intent of the combined filter is to surface the "useful" titles: real content playlists, free of the many near-duplicate obfuscation playlists some studios (e.g. Lionsgate) plant on discs. — [web search result summarizing libbluray-devel filter-dup discussion](https://mailman.videolan.org/pipermail/libbluray-devel/2014-May/001458.html)

#### Inferences
- TITLES_RELEVANT primarily removes two categories: (1) alternate-language/configuration clones that differ only in which clips are swapped in (caught by `_filter_dup`), and (2) looping or menu-style playlists that repeat the same short segment many times (caught by `_filter_repeats`). This means it can incorrectly filter out a legitimate playlist if its clip structure happens to match another playlist's.

#### Gaps
- Whether the 2014 Handbrake patch was eventually merged into upstream libbluray was not confirmed. The current `navigation.c` from upstream (code.videolan.org) could not be retrieved due to access restrictions.
- The exact repeat threshold value used by `_filter_repeats` was not found in any retrievable source.

---

## libbluray and MakeMKV Title Selection

### What does libbluray's TITLES_RELEVANT flag do?

#### Takeaway
`TITLES_RELEVANT` combines two bitmask flags (`TITLES_FILTER_DUP_TITLE | TITLES_FILTER_DUP_CLIP`) and is passed to `bd_get_titles()` to prune playlists that share structure with others already accepted; the third argument, `min_title_length`, provides a separate duration floor in seconds.

#### Cited Findings
- Flag definitions from `src/libbluray/bluray.h`: `TITLES_ALL = 0`, `TITLES_FILTER_DUP_TITLE = 0x01` (remove duplicate titles), `TITLES_FILTER_DUP_CLIP = 0x02` (remove titles that have duplicate clips), `TITLES_RELEVANT = (TITLES_FILTER_DUP_TITLE | TITLES_FILTER_DUP_CLIP)` — [VideoLAN doxygen (redirected)](https://videolan.videolan.me/libbluray/bluray_8h_source.html)
- `bd_get_titles` signature: `BD_PUBLIC uint32_t bd_get_titles(BLURAY *bd, uint8_t flags, uint32_t min_title_length);` — the third argument is a time floor below which titles are excluded — [VideoLAN doxygen](https://videolan.videolan.me/libbluray/bluray_8h_source.html)
- FFmpeg's `libavformat/bluray.c` calls `bd_get_titles(bd->bd, TITLES_RELEVANT, MIN_PLAYLIST_LENGTH)` where `MIN_PLAYLIST_LENGTH` is defined as 180 ("3 min"), then picks the playlist with the longest `info->duration` — [HuggingFace/camenduru FFmpeg mirror](https://huggingface.co/camenduru/ffmpeg-cuda/blob/main/libavformat/bluray.c)
- A 2010 VLC commit used `TITLES_RELEVANT` plus a longest-duration loop to select the main title — [vlc-commits mailing list](https://mailman.videolan.org/pipermail/vlc-commits/2010-October/003757.html)
- Internal filtering in `navigation.c` uses `_filter_dup()` to compare playlists by list_count, clip filename, and in/out times. A 2014 HandBrake-proposed patch also added stream-level comparison (stream type, coding type, PID, language, stream counts) per play item — [libbluray-devel mailing list](https://mailman.videolan.org/pipermail/libbluray-devel/2014-May/001458.html)
- `_filter_repeats` / `_find_repeats` in `navigation.c` drops titles that reuse the same clip with identical in/out times across multiple play items; comment in code says "Ignore titles with repeated segments" — [libbluray-devel mailing list](https://mailman.videolan.org/pipermail/libbluray-devel/2014-May/001458.html); [CentOS git mirror (navigation.c)](https://git.stg.centos.org/source-git/libbluray/blob/c8/f/src/libbluray/bdnav/navigation.h)
- `nav_get_title_list` in `navigation.c` reads the `BDMV/PLAYLIST` directory and builds the title list in filesystem order — [CentOS git mirror](https://git.stg.centos.org/source-git/libbluray/blob/c8/f/src/libbluray/bdnav/navigation.h)
- The title list index returned by `bd_get_titles` is order-dependent: "the playlist is processed in the order that they are read from the PLAYLIST directory" — [HandBrake PR #5985 discussion](https://github.com/HandBrake/HandBrake/pull/5985)

#### Inferences
- `TITLES_FILTER_DUP_CLIP` is the key flag for detecting "play-all" playlists: a play-all that references each episode clip once also makes those clips appear in their individual episode playlists, so those episode clips are "duplicate clips". However the direction of filtering is not certain from available sources: it is unclear whether the play-all or the episode playlist is dropped first.
- The `_filter_repeats` path specifically targets a playlist that reuses the same clip internally (i.e., a clip appears twice in one playlist), which is a different pattern from the play-all case.
- The 2014 stream-level patch status (merged or not) is unknown from these sources; behavior may differ between libbluray versions.

#### Gaps
- The body of `_filter_dup` and `_filter_repeats` in the current upstream libbluray (as opposed to the 2014 patched version) could not be retrieved because code.videolan.org returned an Anubis bot-block, and no readable mirror of the current source was found.
- Whether the 2014 stream-comparison patch was merged upstream or remains only in downstream forks (Nixpkgs, LAV) is unknown.


### Does libbluray expose any "main title" selection beyond duration filtering?

#### Takeaway
No dedicated "main title" API exists; callers that want the main feature must iterate the filtered list from `bd_get_titles()` and apply their own heuristic (typically longest duration).

#### Cited Findings
- `bd_get_titles()` returns a count; callers use `bd_get_title_info(bd, i, 0)` in a loop to read each title's metadata (playlist number, duration, clip count, chapter marks). There is no single function that returns "the main title" — [VideoLAN doxygen](https://videolan.videolan.me/libbluray/bluray_8h.html)
- FFmpeg's `bluray.c` picks the playlist with the longest `info->duration` from the filtered set when no playlist is pre-selected — [HuggingFace/camenduru FFmpeg mirror](https://huggingface.co/camenduru/ffmpeg-cuda/blob/main/libavformat/bluray.c)
- mpv stores the count from `TITLES_RELEVANT` and exposes it as the "titles" property; it does not expose a "main" title index — [mpv git mirror](https://git.quad4.io/Mirrors/mpv/commit/c9a740fccd1128e43542beeec6f50bc59c2bddb9)
- `bd_get_disc_info()` returns disc-level metadata including a `first_play_supported` field and `top_menu_supported`, but these do not directly identify the main feature playlist — [VideoLAN doxygen](https://videolan.videolan.me/libbluray/bluray_8h.html)

#### Inferences
- The conventional pattern (FFmpeg, VLC, HandBrake) is: call `bd_get_titles(TITLES_RELEVANT, min_len)`, then pick longest duration from the result.
- For TV series discs, this convention fails because multiple episode playlists of equal or similar length exist; callers must present all filtered titles to the user.

#### Gaps
- Whether `bd_get_disc_info()` returns a "top-level playlist" identifier that could serve as a main-feature hint is not confirmed from available sources.


### How does MakeMKV select which titles to show as "main" entries?

#### Takeaway
MakeMKV is closed source (the binary portion is proprietary); its title selection uses Java-based "fake playlist" detection for obfuscated discs and a segment-map identity check for duplicates. Forum evidence shows it logs "title N is the same as title M, and was therefore skipped" for dropped entries.

#### Cited Findings
- MakeMKV's log emits a message of the form "title 6 is the same as title 7, and was therefore skipped" when it drops a playlist — [MakeMKV forum, Feature Request – Show Duplicate Titles](https://forum.makemkv.com/forum/viewtopic.php?p=52406)
- On discs with Java playlist obfuscation, MakeMKV uses a Java Runtime Environment to detect fake playlists and tags the identified main feature with "(FPL_MainFeature)" in the title list — [MakeMKV forum, detect fake playlists](https://forum.makemkv.com/forum/viewtopic.php?p=95219)
- Version 1.16.4 (2021) brought "much better support for discs with Java playlist obfuscation" — [VideoHelp MakeMKV version history](https://videohelp.com/software/MakeMKV/version-history)
- For byte-identical .mpls files, the MakeMKV log reports they are identical, and one is silently dropped; a user workaround is to delete the chosen .mpls from a decrypted backup so MakeMKV falls through to the alternate — [MakeMKV forum, Grand Budapest Hotel thread](https://forum.makemkv.com/forum/viewtopic.php?p=76586)
- On multi-angle discs (e.g., Grand Budapest Hotel), MakeMKV lists the same playlist once per angle; a second playlist with a different number but similar content is skipped as "equal" — [MakeMKV forum](https://forum.makemkv.com/forum/viewtopic.php?p=78098)
- Users describe a duplicate using identical segment maps (same .m2ts references); the "segment map" visible in the MakeMKV UI is the list of .m2ts clips a playlist references — [MakeMKV forum](https://forum.makemkv.com/forum/viewtopic.php?p=77981)

#### Inferences
- MakeMKV's non-Java duplicate check appears to compare segment identity (which .m2ts clips appear in the playlist and in what order), similar to libbluray's `_filter_dup` clip-filename comparison.
- The FPL_MainFeature path for Java discs is a separate, more sophisticated analysis that runs only when Java is available.

#### Gaps
- MakeMKV's binary portion is proprietary; the exact algorithm (whether it compares by duration, clip list, stream metadata, or all three) is not publicly documented.
- Whether MakeMKV uses `min_title_length` filtering before showing the title list is not confirmed.
- Version 1.17.x (2023–2024) release notes do not mention changes to title selection logic — [VideoHelp MakeMKV version history](https://videohelp.com/software/MakeMKV/version-history)


### On a TV series Blu-ray: does MakeMKV show all playlists or just primary ones?

#### Takeaway
MakeMKV shows all playlists that pass its duplicate filter; episodes appear as individual titles alongside any play-all playlist. Alternate-language playlists (e.g., 00800 vs. 00801) may or may not be filtered depending on whether MakeMKV considers them identical.

#### Cited Findings
- Episodes on a TV series disc appear as separate titles identified by duration and chapter count. There is no automatic labelling of episodes; user must match durations — [MakeMKV forum, How to tell which title is which episode](https://forum.makemkv.com/forum/viewtopic.php?p=7382)
- Users report that episodes generally run in either .mpls or .m2ts filename order, which helps with same-duration episodes — [MakeMKV forum](https://forum.makemkv.com/forum/viewtopic.php?p=122607)
- The "play-all" title is identified by having a large chapter count and large file size; users manually exclude it when ripping individual episodes — [MakeMKV forum](https://forum.makemkv.com/forum/viewtopic.php?p=122116)
- When a disc uses "fake Playlist" protection, MakeMKV may only identify episodes 1 & 2 on a 4-episode disc or show 300 identical titles — [MakeMKV forum, Mr. Selfridge S4 thread](https://forum.makemkv.com/forum/viewtopic.php?p=60109)
- On movie discs, alternate-language playlists (00800 English, 00801 Spanish/French or Japanese) differ only in opening title cards and credits; MakeMKV sometimes shows both — [MakeMKV forum Redbox thread](https://forum.makemkv.com/forum/viewtopic.php?p=68872); [MakeMKV forum](https://forum.makemkv.com/forum/viewtopic.php?p=68915)
- Disney and Fox discs follow a pattern where 00800.mpls is the English version and others are alternates; the exact filtering behavior depends on stream metadata differences — [MakeMKV forum](https://forum.makemkv.com/forum/viewtopic.php?p=68914)
- A forum user observed that MakeMKV filtered episodes 3–5 on one disc as "the same as in title 1", incorrectly collapsing them — [MakeMKV forum, Feature Request – Show Duplicate Titles](https://forum.makemkv.com/forum/viewtopic.php?p=52373)

#### Inferences
- The 01xxx vs. 00xxx alternate playlist pattern for TV series was not found in the searched sources; the 00800/00801 pattern is confirmed only for movie discs.
- MakeMKV's duplicate filter can produce false positives on TV series, collapsing distinct episodes if their clip structure happens to match.

#### Gaps
- No source confirms how MakeMKV specifically handles the 01xxx MPLS range for TV series discs vs. 00xxx primary playlists.
- Whether MakeMKV uses clip count (number of PlayItems) as a signal to detect play-all vs. episode is not documented in any found source.


### Does libbluray use PlayItem (clip) count to detect play-all playlists?

#### Takeaway
`TITLES_FILTER_DUP_CLIP` and `_filter_repeats` together address the play-all problem indirectly: the former drops titles that share clips with another title already accepted, the latter drops titles that reuse the same clip internally; neither uses raw clip count as a direct discriminator.

#### Cited Findings
- `_filter_repeats` looks for play items in the same playlist that reference the same clip with the same in/out times and removes such titles — comment: "Ignore titles with repeated segments" — [libbluray-devel mailing list](https://mailman.videolan.org/pipermail/libbluray-devel/2014-May/001458.html)
- `BLURAY_TITLE_INFO` struct includes a clip count alongside duration and chapter data — [VideoLAN doxygen](https://videolan.videolan.me/libbluray/bluray_8h.html)
- The HandBrake PR discussion (2024) notes that `TITLES_FILTER_DUP_CLIP` removes titles with duplicate clips without dependency on which title was seen first — [HandBrake PR #5985](https://github.com/HandBrake/HandBrake/pull/5985)
- `bd_list_titles` man page (Debian 12) documents `min_title_length` as the duration floor but lists no "clip count minimum" parameter — [DOKK manpages](https://dokk.org/manpages/debian/12/libbluray-bin/bd_list_titles.1.en)

#### Inferences
- A play-all playlist for a 4-episode disc would reference each of the 4 episode clips exactly once. Those same clips also appear in each individual episode playlist. `TITLES_FILTER_DUP_CLIP` would remove the play-all (or the individual episodes) depending on filesystem order.
- The `_filter_repeats` path is specifically for disc-level gimmicks (e.g., a single large playlist with all episodes interleaved that references certain clips twice).
- Neither mechanism labels a playlist as "play-all"; the effect is structural rather than semantic.

#### Gaps
- Exact behavior of `TITLES_FILTER_DUP_CLIP` when a play-all and individual episode playlists are both present (which is dropped: play-all or episodes?) could not be confirmed without reading the current `navigation.c` body.


### What is libbluray/MakeMKV's "duplicate" title detection algorithm?

#### Takeaway
libbluray's `_filter_dup()` does a structural comparison of MPLS play-item lists (clip filename + in/out times); a 2014 patch proposed adding stream-attribute comparison per play item to reduce false positives. MakeMKV uses a separate (closed-source) identity check based on segment maps.

#### Cited Findings
- The baseline `_filter_dup` in `navigation.c` compares: `pl->list_count` (number of play items), and for each play item: clip filename, `in_time`, `out_time`. If all match, the playlist is a duplicate — [libbluray-devel mailing list](https://mailman.videolan.org/pipermail/libbluray-devel/2014-May/001458.html)
- The 2014 HandBrake-proposed patch to `_filter_dup` added: per-play-item stream type counts (`num_video`, `num_audio`, `num_pg`, `num_ig`, `num_secondary_audio`, `num_secondary_video`) and per-stream field comparison (`stream_type`, `coding_type`, `pid`, `subpath_id`, `subclip_id`, `format`, `rate`, `char_code`, `lang[4]`) — [libbluray-devel mailing list](https://mailman.videolan.org/pipermail/libbluray-devel/2014-May/001458.html)
- The patch was described as carried in Nixpkgs ("Make it smarter about filtering duplicates") — [alioth.systems nixpkgs mirror](https://git.alioth.systems/mirrors/nixpkgs/commit/66216ea6db71c59505b1144432233f6fbb1d1561)
- MakeMKV deduplicates by segment-map identity; users and the MakeMKV log message use "same" to mean the .m2ts clip sequence is identical — [MakeMKV forum](https://forum.makemkv.com/forum/viewtopic.php?p=52406); [MakeMKV forum](https://forum.makemkv.com/forum/viewtopic.php?p=77981)

#### Inferences
- Before the 2014 patch, a playlist with the same clips but a different audio language track (different PIDs or language codes) would pass through `_filter_dup` as different — consistent with alternate-language playlists being preserved.
- After the 2014 patch, those alternate-language playlists would be treated as duplicates and dropped — which could explain MakeMKV over-filtering on some discs.

#### Gaps
- Whether the 2014 stream-comparison patch was ever merged into the official libbluray repository (not just Nixpkgs) is unknown.
- Whether libbluray's current upstream `_filter_dup` uses baseline or patched comparison is not confirmed.


### Does HandBrake use libbluray, or a separate MPLS parser?

#### Takeaway
HandBrake uses libbluray directly through its `libhb/bd.c` wrapper; there is no separate MPLS parser. The wrapper calls `bd_get_titles()` with `TITLES_FILTER_DUP_CLIP` (always) plus `TITLES_FILTER_DUP_TITLE` (unless the user enables "keep duplicate titles"), then sorts results by MPLS number.

#### Cited Findings
- HandBrake's `libhb/bd.c` (the Blu-ray handler, confirmed file exists in the repo) includes `libbluray/bluray.h` and calls `bd_open()`, `bd_get_titles()`, `bd_get_title_info()`, `bd_select_playlist()`, and `bd_select_angle()` — [HandBrake bd.c, fetched via GitHub API from HandBrake/HandBrake master]
- The flags used: `uint8_t flags = TITLES_FILTER_DUP_CLIP; if (!keep_duplicate_titles) { flags |= TITLES_FILTER_DUP_TITLE; }` — `min_title_length` is 0 (no duration floor) — [HandBrake bd.c, fetched via GitHub API]
- After scanning, `qsort(d->title_info, d->title_count, sizeof(BLURAY_TITLE_INFO*), title_info_compare_mpls)` sorts titles by MPLS number — [HandBrake bd.c, fetched via GitHub API]
- HandBrake PR #5985 (merged July 29, 2024, milestone 1.9.0) added `--keep-duplicate-titles` CLI flag and corresponding GUI preferences for Mac, Linux, and Windows to expose the `TITLES_FILTER_DUP_TITLE` toggle — [HandBrake PR #5985](https://github.com/HandBrake/HandBrake/pull/5985)
- `hb_bd_init()` accepts a `keep_duplicate_titles` integer parameter stored in `hb_bd_t` — [HandBrake bd.c, fetched via GitHub API]
- When libbluray cannot open the disc (`bd == NULL`), HandBrake logs "bd: not a bd - trying as a stream/file instead" and falls back to DVD/stream handling — [HandBrake bd.c, fetched via GitHub API]; confirmed by user forum reports [HandBrake forum](https://forum.handbrake.fr/viewtopic.php?p=108684)

#### Inferences
- HandBrake never picks a "main title" automatically; it scans all filtered titles, sorts by MPLS number, and presents the list to the user. The user or CLI caller selects the title.
- Setting `min_title_length=0` means HandBrake shows even very short playlists (trailers, menus) if they pass the duplicate filter.
- The MPLS sort means title 0 in HandBrake corresponds to the lowest-numbered .mpls file, not the longest or the first encountered.

#### Gaps
- The `title_info_compare_mpls` sort comparator function body (ascending or descending MPLS order) was not retrieved.
- HandBrake's behavior when libbluray returns 0 titles but a `BDMV/index.bdmv` exists (e.g., encrypted disc) was not investigated.

---

## Blu-ray Tools and Edge Cases: Consumer/Prosumer Playlist Handling

### VLC + libbluray: Title Presentation

#### Takeaway
VLC relies entirely on libbluray for title enumeration. libbluray passes all non-filtered titles to VLC; VLC itself does not add any additional filtering layer. The effective set shown depends on what libbluray's `bd_get_titles()` returns after applying its built-in duplicate and length filters. Without BD-J (Java) support, menus are dropped and playback falls back to the main title as detected by libbluray.

#### Cited Findings
- VLC's Blu-ray title log reports counts split by type, e.g. `HDMV Titles: 19, BD-J Titles: 0, Other: 0`; these are diagnostic, not a user-configurable filter — [VideoLAN forum thread](https://forum.videolan.org/viewtopic.php?p=484741)
- When BD-J menus are unsupported, libbluray logs `BD-J menus not supported` and then `Playing without menus`; a disc with `BD-J Titles: 79` showed many titles skipped due to missing Java support — [Ubuntu 18.04 VLC/Blu-ray forum thread](https://forum.videolan.org/viewtopic.php?p=493255)
- VLC title numbers are used by community members as a reference: e.g., "the title VLC plays is #26", and they cross-check against MakeMKV title listings — [MakeMKV forum: playlist obfuscation thread](https://forum.makemkv.com/forum/viewtopic.php?p=139239)
- For menu support, libbluray also requires BD-J jar files; without them, only HDMV-based discs get menus — [MakeMKV forum: BD-J install thread](https://forum.makemkv.com/forum/viewtopic.php?p=186594)
- Disc-specific decryption keys (VUK from AACS keydb) are also required for commercial discs; libbluray alone does not decrypt — general libbluray documentation

#### Inferences
- VLC effectively exposes whatever libbluray's duplicate-filter and minimum-length filter pass through; for a disc with 300+ fake playlists, VLC would show a large title list unless libbluray's duplicate filter removes them.
- Without BD-J (the typical Linux situation), VLC falls back to the libbluray main-title selection heuristic, which may not match disc menus that rely on Java for "Play All" logic.

#### Gaps
- No official VLC documentation found that specifies a maximum or minimum title count shown to the user.
- VLC's own filtering layer (if any) between libbluray's title list and the UI title list was not confirmed in public source or docs.


### HandBrake Blu-ray Scanning Heuristics

#### Takeaway
HandBrake scans all titles above a configurable minimum duration (default 10 seconds), delegates duplicate filtering entirely to libbluray via `TITLES_FILTER_DUP_CLIP`/`TITLES_FILTER_DUP_TITLE` flags, then selects the "main feature" using `hb_bd_main_feature()`, which picks the longest title weighted by video format rank. There is no episode detection heuristic built into HandBrake itself.

#### Cited Findings
- HandBrakeCLI `--min-duration` defaults to 10 seconds; titles shorter than this are not scanned; this rule only applies to disc-based sources (Blu-ray and DVD), not regular video files — [HandBrakeCLI man page (Debian)](https://dyn.manpages.debian.org/testing/handbrake-cli/HandBrakeCLI.1); [HandBrake 1.3.0 release notes (Neowin)](https://www.neowin.net/news/handbrake-130)
- HandBrake's `scan.c`: `hb_bd_init()` is called if the input path has no known video extension; it always passes `TITLES_FILTER_DUP_CLIP` and by default also `TITLES_FILTER_DUP_TITLE` to libbluray, unless `keep_duplicate_titles` is set — [HandBrake GitHub: libhb/scan.c](https://github.com/HandBrake/HandBrake/blob/master/libhb/scan.c)
- HandBrake's `hb_bd_main_feature()` picks the title with the longest duration among those whose duration is ≥70% of the longest seen; ties are broken by video format rank (a lookup table), then duration, then chapter count — [HandBrake GitHub: libhb/bd.c](https://github.com/HandBrake/HandBrake/blob/master/libhb/bd.c)
- Chapters that start within 1.5 seconds of a title's end are dropped from that title — [HandBrake GitHub: libhb/bd.c](https://github.com/HandBrake/HandBrake/blob/master/libhb/bd.c)
- Titles where `DecodePreviews()` finds no decodable frames are removed from results after scanning — [HandBrake GitHub: libhb/scan.c](https://github.com/HandBrake/HandBrake/blob/master/libhb/scan.c)
- Third-party script AutoHandbrake adds an episode-grouping heuristic: it looks for a group of sequential, similar-length titles matching a minimum duration, then offers to rip them as numbered episodes — [AutoHandbrake GitHub](https://github.com/marxjohnson/AutoHandbrake)
- A community workaround for anime discs (Squid Girl) was to make a decrypted backup with MakeMKV, then run HandBrake on the backup folder to get a single large file with chapter markers, which could then be split — [MakeMKV forum](https://forum.makemkv.com/forum/viewtopic.php?p=82552)

#### Inferences
- For a TV series disc with 4 episodes of ~45 minutes, HandBrake will likely show all 4 as separate titles (plus any extras above 10 seconds) because no one title is 70%+ of the others—so the main-feature heuristic may not collapse them. The user still needs to know which title number maps to which episode.
- For "play all" playlists that are simply the longest title, HandBrake's main-feature selection will prefer them, potentially surfacing the play-all as the default encode target.

#### Gaps
- The exact default value for `max_duration` in HandBrake's Blu-ray scanning is not confirmed in public documentation.
- HandBrake's video format rank lookup table values and what they encode (codec? resolution?) were not confirmed from the source snippet seen.


### Plex Blu-ray Disc Scanning

#### Takeaway
Plex does not support direct Blu-ray disc or BDMV folder scanning for episode matching. It expects individual pre-ripped video files named following SxxExx conventions. Attempting to point Plex at a BDMV structure results in either no recognition or incorrect file-to-episode mapping.

#### Cited Findings
- A Plex forum user who asked how to play BDMV folders was told "No," with a pointer to rip with MakeMKV instead — [Plex forum: BDMV play thread](https://forums.plex.tv/t/how-do-i-mak-plex-play-dbmv-folders/313948)
- Plex's scanning is based on file naming conventions (SxxExx) that match against TheTVDB or TheMovieDB; the scanner is "relatively flexible for movies, pretty strict for TV shows" — [Plex support](https://support.plex.tv/?p=46272)
- An Infuse + Plex user found that pointing Plex at a BDMV caused numbered `.m2ts` files to appear instead of movies — [Infuse community thread](https://community.firecore.com/t/plex-infuse-bdmv/20496)
- Plex's DVD scanner mis-identified a 4-episode TV DVD as episodes 1–16 by running VOB files directly instead of IFO-guided navigation — [Plex forum: TV DVD scanner](https://forums.plex.tv/t/tv-dvd/6074)
- Plex stacked-media (multi-part files) has limits: max 8 parts, and not all Plex clients support it — [Plex forum: complex naming](https://forums.plex.tv/t/complex-media-naming-organization-question/141171)
- A Jellyfin forum note states that "finding out what a BDMV contains can be either very hard or impossible" — [Jellyfin forum](https://forum.jellyfin.org/printthread.php?tid=3258)

#### Inferences
- For BD disc rips to work correctly in Plex, each episode must be individually demuxed/remuxed to its own MKV with correct SxxExx naming; the underlying MPLS selection must be done by the user or by MakeMKV before any Plex involvement.
- No media server (Plex, Emby, Jellyfin) implements reliable MPLS-level episode detection; the responsibility sits with ripping tools.

#### Gaps
- No official Plex documentation on Blu-ray disc image support was found; the confirmed answer is that disc images/BDMV are unsupported.
- Emby's BDMV support (broken in version 4.9.5.0 per a forum thread) was not fully investigated.


### TV Series Blu-ray Structural Patterns Causing Problems

#### Takeaway
The most common problem structures are: (1) fake/decoy playlists (hundreds of near-identical MPLS files designed to deter ripping), (2) "play all" playlists built with a single long segment instead of multiple episode-length segments with chapter markers, (3) BD-J Java-driven play ordering that hides episode sequence from static playlist inspection, and (4) duplicate title entries where only one has chapter information.

#### Cited Findings
- Fake/decoy playlists: discs like *John Wick* have over 300 duplicate title entries; *Laurel & Hardy Year Two* also uses this pattern; "usually when there are fake playlists there are hundreds of them" — [MakeMKV forum: fake playlist help](https://forum.makemkv.com/forum/viewtopic.php?p=173579); [MakeMKV forum: fake playlist feature request](https://forum.makemkv.com/forum/viewtopic.php?p=196100)
- "Play All" can be implemented three different ways: (a) a single MPLS listing all episode segments in order, (b) a single segment containing all episodes with chapter markers, or (c) Java code that sequences playback — only cases (a) and (b) are detectable from MPLS inspection — [MakeMKV forum: segment map explanation](https://forum.makemkv.com/forum/viewtopic.php?p=53072)
- *Band of Brothers* Blu-ray disc 3: multiple titles of identical duration (4 titles at 1:07:20, 4 at 55:42); "hidden tracks" distinguish the 4 variants of each episode, not duration — [VideoHelp forum: Which Title thread](https://forum.videohelp.com/threads/350950-Which-Title)
- *Rick and Morty* Season 1 Blu-ray: rip failures on specific titles (7, 8, and 11); title 11 is "a combination of all episodes in 1 large file"; disabling subtitles on failed tracks allows successful rip — [MakeMKV forum: Rick and Morty S1 rip errors](https://forum.makemkv.com/forum/viewtopic.php?p=56602)
- *Rick and Morty* Season 3: video present but no audio — [MakeMKV forum: Rick and Morty S3](https://forum.makemkv.com/forum/viewtopic.php?p=72343)
- *Squid Girl* (anime): MakeMKV produced fragments instead of episodes; fix was a decrypted backup processed by HandBrake to yield a single file with chapter markers — [MakeMKV forum](https://forum.makemkv.com/forum/viewtopic.php?p=82552)
- *Adventure Time* Australian Season 7: only 2-minute snippets per episode; normal structure is a single track with all episodes — [MakeMKV forum](https://forum.makemkv.com/forum/viewtopic.php?p=82555)
- *Transformers Prime* Season 1 Disc 3: one episode missing; debug log showed the relevant playlist skipped as a duplicate — [MakeMKV forum](https://forum.makemkv.com/forum/viewtopic.php?p=63515)
- *South Park* Season 15 Disc 2: episode 4 consistently not detected across multiple MakeMKV versions — [MakeMKV forum](https://forum.makemkv.com/forum/viewtopic.php?p=63510)
- *Star Trek: TNG* Blu-ray set: random pressing defects causing individual episodes to be unreadable on specific discs — [MakeMKV forum](https://forum.makemkv.com/forum/viewtopic.php?p=63507)
- *Poldark* Season 2: playlist numbering does not match episode order; "don't just assume that title 205 is episode 1" — [MakeMKV forum](https://forum.makemkv.com/forum/viewtopic.php?p=53072)
- Prison Break Season 1 (German release): all discs contain same tracks multiple times; MakeMKV cannot display differences — [MakeMKV forum](https://forum.makemkv.com/forum/viewtopic.php?p=80252)

#### Inferences
- Duplicate playlists with near-identical durations are the dominant anti-ripping technique; a detector relying solely on duration will fail here.
- The segment map (PlayItem list) is more discriminating than duration: a play-all playlist typically has N segments (one per episode), while a single-episode playlist has 1.

#### Gaps
- No specific structural documentation for *Cowboy Bebop* Blu-ray was found (reported problems were disc readability/scratches, not MPLS structure).
- No specific structural documentation for *The Prisoner* Blu-ray was found in ripping community sources.
- No confirmed community reports on *Rick and Morty* Blu-ray whether the failure is due to playlist structure or disc mastering defects.


### PlayItem Count as Distinguisher: Play-All vs. Single Episode

#### Takeaway
Segment/PlayItem count is a reliable but not sufficient heuristic: a play-all playlist typically lists N clips (one per episode) in its segment map, while a single-episode playlist lists 1 or 2. However, three important edge cases exist: (1) all-episodes-in-one-segment discs use 1 segment for a play-all, detectable only by duration + chapter count; (2) some discs pad MPLS files to hide real runtime; (3) Java-driven play-alls have no corresponding MPLS at all.

#### Cited Findings
- Confirmed heuristic from MakeMKV community: "If there's five episodes on each disc, you may see a segment map like '1,2,3,4,5'...if you also see a .mpls title with a segment map of '1' then you know that is the first episode by itself" — [MakeMKV forum: segment map explanation](https://forum.makemkv.com/forum/viewtopic.php?p=53072)
- Play-all MPLS is also the best way to determine episode order because episode segments are not always numbered sequentially — [MakeMKV forum](https://forum.makemkv.com/forum/viewtopic.php?p=53383)
- Single-segment play-all: "Some have single segment with all the episodes crammed into it, hopefully with chapter markers in between" — [MakeMKV forum](https://forum.makemkv.com/forum/viewtopic.php?p=53127)
- BD-J play-all: "Presumably others have a bit of Java code that provides the play-all functionality. In this case, MakeMKV doesn't really have a way to show that to you" — [MakeMKV forum](https://forum.makemkv.com/forum/viewtopic.php?p=53072)
- Padding: "Some Blu-rays are authored with a bazillion tracks of the same movie...the player runs a small Java program to determine which track is the right one" — [MakeMKV forum: segment map thread](https://forum.makemkv.com/forum/viewtopic.php?p=53127)
- A title appearing twice, once with chapters and once without, should prefer the version with chapters — [MakeMKV forum](https://forum.makemkv.com/forum/viewtopic.php?p=136962)
- `bluback` (a Rust Blu-ray ripper library) uses a configurable minimum playlist duration (default: 900 seconds) for episode detection alongside chapter marker extraction — [bluback 0.7.1 crate docs](https://docs.rs/crate/bluback/0.7.1)
- MKVToolNix user: a 10-episode season where playlist numbers don't match episode order; recommends comparing runtimes or watching clips to establish the mapping — [MKVToolNix help forum: segment map for TV series](https://help.mkvtoolnix.download/t/segment-map-for-tv-series/1513)

#### Inferences
- A robust detector should combine: (a) PlayItem/segment count to distinguish multi-episode from single-episode playlists, (b) minimum duration threshold to filter extras/trailers, (c) chapter count as a secondary signal for single-segment all-episodes case, and (d) cross-reference the play-all playlist's segment order to determine episode sequence.
- PlayItem count alone is not sufficient for the single-segment-all-episodes case; chapter markers within that segment are the only structural signal.

#### Gaps
- No formal Blu-ray specification document was referenced in community sources to confirm the exact PlayItem/PlayListMark binary structure; all findings are from tool behavior and forum observation.
- The exact threshold for what constitutes a "short" extra vs. a "real" episode in automated tools varies: HandBrake default is 10 seconds, bluback default is 900 seconds; no consensus on the best value for anime (typically 22-24 min episodes) vs. drama (42-50 min).


### Community Consensus: Safest Identification Strategy

#### Takeaway
The community consensus is: (1) use BDInfo to enumerate playlists, (2) use the segment map to find playlists with matching segment counts to the expected episode count, (3) cross-reference the play-all playlist's segment order for episode sequence, (4) confirm by brief playback or chapter-time comparison, and (5) check DVDCompare.net for release-specific mappings.

#### Cited Findings
- DVDCompare.net is recommended for release-specific disc information including playlist-to-episode mappings — [MakeMKV forum: segment map thread](https://forum.makemkv.com/forum/viewtopic.php?p=53383); [VideoHelp forum](https://forum.videohelp.com/threads/350950-Which-Title)
- BDInfo: scan the disc/backup to get the two longest titles first and learn which MPLS file maps to each — [VideoHelp forum: Which Title thread](https://forum.videohelp.com/threads/350950-Which-Title)
- For fake playlists: right-click the disc tree in MakeMKV, unselect all, then pick real titles by checking segment maps — [MakeMKV forum: fake playlist help](https://forum.makemkv.com/forum/viewtopic.php?p=173579)
- MakeMKV's INFO window shows segment maps; comparing segment maps of individual titles against the play-all playlist confirms episode identity — [MakeMKV forum](https://forum.makemkv.com/forum/viewtopic.php?p=144217)
- When two entries appear for the same title, keep the one with chapters — [MakeMKV forum](https://forum.makemkv.com/forum/viewtopic.php?p=136962)
- Playlist numbers are not always sequential or ordered; always verify — [MakeMKV forum: Poldark thread](https://forum.makemkv.com/forum/viewtopic.php?p=53072)

#### Inferences
- No purely automated solution exists that works for all discs; human verification (brief playback or chapter-time check) remains necessary for unusual discs.
- For an automated tool targeting common cases, the segment-map approach combined with play-all cross-referencing covers the majority of well-authored series Blu-rays.

#### Gaps
- No tool other than MakeMKV and BDInfo was found that implements a reliable automated episode-detection pipeline for Blu-ray series discs.
- `bluback` (Rust) attempts this via duration + chapter extraction but is not widely used or benchmarked against problem discs; its edge case coverage is unknown.


### libbluray Internal Filtering Logic

#### Takeaway
libbluray's `nav_find_main_title()` selects the longest playlist that contains no duplicate clips. Duplicate-clip and duplicate-title filtering are exposed as API flags (`TITLES_FILTER_DUP_CLIP`, `TITLES_FILTER_DUP_TITLE`). A minimum title length parameter was added to `bd_get_titles()` in 2011. As of 2019, codec type (preferring HEVC) was added as a tiebreaker.

#### Cited Findings
- Original main-title selection: "find the playlist for the main title by picking the longest title that contains no duplicate clips" — [libbluray navigation.h, code.videolan.org](https://code.videolan.org/videolan/libbluray/-/blob/8014175c0c0a450d93d710edf836ca30b5938502/src/libbdnav/navigation.c)
- `_filter_dup`, `_find_repeats`, `_filter_repeats` helpers in `navigation.c` ignore titles with repeated segments identified by matching clip ID plus in and out times — [libbluray navigation.c (CentOS snapshot)](https://git.stg.centos.org/source-git/libbluray/raw/4331df799a6453407bd4175499c11617e982cee7/f/src/libbluray/bdnav/navigation.c)
- 2019 commit: codec comparison added; HEVC preferred over AVC/other formats in main title selection — [libbluray commit history, code.videolan.org](https://code.videolan.org/videolan/libbluray)
- 2011 commit: `min_title_length` parameter added to `bd_get_titles()` — [libbluray commit (code.videolan.org)](https://code.videolan.org/videolan/libbluray)
- HandBrake always passes `TITLES_FILTER_DUP_CLIP`; also passes `TITLES_FILTER_DUP_TITLE` unless `keep_duplicate_titles` is set — [HandBrake libhb/bd.c](https://github.com/HandBrake/HandBrake/blob/master/libhb/bd.c)
- HandBrake's `hb_bd_main_feature()`: a title is a candidate if duration ≥ 70% of the longest seen and video format value < 8; winner is highest-ranked format, with duration and chapter count as tiebreakers — [HandBrake libhb/bd.c](https://github.com/HandBrake/HandBrake/blob/master/libhb/bd.c)

#### Inferences
- For discs with many fake playlists pointing to the same M2TS clips (duplicate clip content), `TITLES_FILTER_DUP_CLIP` should reduce the displayed list significantly, but only if the fake playlists literally reuse the same clip files.
- For fake playlists pointing to slightly different out-of-order assemblies of the same clips, the duplicate filter may not reduce the list because the in/out times differ.

#### Gaps
- The exact current source of `nav_find_main_title()` at libbluray HEAD was not fetched (CentOS mirror 404'd); findings are from an older snapshot and commit messages.
- The video format rank lookup table in HandBrake's `hb_bd_main_feature()` was not inspected; it is not clear whether it prioritizes by codec, resolution, or both.

## Sources

Every link cited above, in order of first use.

- [Wikibooks User:Bdinfo/mpls](https://en.wikibooks.org/wiki/User:Bdinfo/mpls)
- [LAV libbluray commit](https://gitea.1f0.de/LAV/libbluray/commit/768d9c6add9b7e42651e31be055539c4ecdd8ba2)
- [docs.rs mpls crate](https://docs.rs/mpls/latest/mpls)
- [libbluray clpi_data.h](https://git.stg.centos.org/source-git/libbluray/blob/4331df799a6453407bd4175499c11617e982cee7/f/src/libbluray/bdnav/clpi_data.h)
- [MakeMKV forum, segment map explanation](https://forum.makemkv.com/forum/viewtopic.php?p=53072)
- [MKVToolNix forum](https://help.mkvtoolnix.download/t/segment-map-for-tv-series/1513)
- [MakeMKV forum, Rogue One thread](https://forum.makemkv.com/forum/viewtopic.php?p=55134)
- [libbluray bluray.h](https://videolan.videolan.me/libbluray/bluray_8h_source.html)
- [libbluray-devel mailing list, 2014](https://mailman.videolan.org/pipermail/libbluray-devel/2014-May/001457.html)
- [libbluray commit history](https://code.videolan.org/videolan/libbluray)
- [FFmpeg bluray.c, camenduru mirror](https://huggingface.co/camenduru/ffmpeg-cuda/blob/main/libavformat/bluray.c)
- [MakeMKV forum](https://forum.makemkv.com/forum/viewtopic.php?p=52406)
- [MakeMKV forum](https://forum.makemkv.com/forum/viewtopic.php?p=95219)
- [VideoHelp MakeMKV version history](https://videohelp.com/software/MakeMKV/version-history)
- [PR #5985](https://github.com/HandBrake/HandBrake/pull/5985)
- [HandBrake libhb/bd.c](https://github.com/HandBrake/HandBrake/blob/master/libhb/bd.c)
- [MakeMKV forum](https://forum.makemkv.com/forum/viewtopic.php?p=173579)
- [MakeMKV forum](https://forum.makemkv.com/forum/viewtopic.php?p=56602)
- [VideoHelp forum](https://forum.videohelp.com/threads/350950-Which-Title)
- [MakeMKV forum](https://forum.makemkv.com/forum/viewtopic.php?p=63515)
- [MakeMKV forum](https://forum.makemkv.com/forum/viewtopic.php?p=63510)
- [libbluray mpls_data.h via centos mirror](https://git.stg.centos.org/source-git/libbluray/blob/c8/f/src/libbluray/bdnav/mpls_data.h)
- [BLURAY_DISC_INFO doxygen](https://videolan.videolan.me/libbluray/structBLURAY__DISC__INFO.html)
- [Web search result citing libbluray clpi_dump.c](https://git.stg.centos.org/source-git/libbluray/blob/c8/f/src/devtools/clpi_dump.c)
- [fileinfo.com .MPLS extension](https://fileinfo.com/extension/mpls)
- [MakeMKV forum](https://forum.makemkv.com/forum/viewtopic.php?p=80956)
- [MakeMKV forum](https://forum.makemkv.com/forum/viewtopic.php?p=55723)
- [MakeMKV forum](https://forum.makemkv.com/forum/viewtopic.php?p=142684)
- [MakeMKV forum](https://forum.makemkv.com/forum/viewtopic.php?p=138401)
- [MakeMKV forum](https://forum.makemkv.com/forum/viewtopic.php?p=123032)
- [MakeMKV forum](https://forum.makemkv.com/forum/viewtopic.php?p=123405)
- [MakeMKV forum](https://forum.makemkv.com/forum/viewtopic.php?p=144217)
- [pypi pyparsebluray](https://pypi.org/project/pyparsebluray/0.1.2)
- [Scribd BDedit doc](https://www.scribd.com/document/952826306/BDedit)
- [libbluray navigation.c centos mirror](https://git.stg.centos.org/source-git/libbluray/raw/4331df799a6453407bd4175499c11617e982cee7/f/src/libbluray/bdnav/navigation.c)
- [web search result citing libbluray commit history](https://code.videolan.org/videolan/libbluray/-/blob/7cd4a904ee2589586e6dc3d57944a3377e093310/src/libbdnav/navigation.c)
- [mpv stream_bluray.c (tjdev mirror)](https://git.tjdev.de/mirror/mpv/src/commit/408b7eecee2283a6e373cff03bb3156bd721632f/stream/stream_bluray.c)
- [web search result summarizing libbluray-devel filter-dup discussion](https://mailman.videolan.org/pipermail/libbluray-devel/2014-May/001458.html)
- [vlc-commits mailing list](https://mailman.videolan.org/pipermail/vlc-commits/2010-October/003757.html)
- [CentOS git mirror (navigation.c)](https://git.stg.centos.org/source-git/libbluray/blob/c8/f/src/libbluray/bdnav/navigation.h)
- [VideoLAN doxygen](https://videolan.videolan.me/libbluray/bluray_8h.html)
- [mpv git mirror](https://git.quad4.io/Mirrors/mpv/commit/c9a740fccd1128e43542beeec6f50bc59c2bddb9)
- [MakeMKV forum, Grand Budapest Hotel thread](https://forum.makemkv.com/forum/viewtopic.php?p=76586)
- [MakeMKV forum](https://forum.makemkv.com/forum/viewtopic.php?p=78098)
- [MakeMKV forum](https://forum.makemkv.com/forum/viewtopic.php?p=77981)
- [MakeMKV forum, How to tell which title is which episode](https://forum.makemkv.com/forum/viewtopic.php?p=7382)
- [MakeMKV forum](https://forum.makemkv.com/forum/viewtopic.php?p=122607)
- [MakeMKV forum](https://forum.makemkv.com/forum/viewtopic.php?p=122116)
- [MakeMKV forum, Mr. Selfridge S4 thread](https://forum.makemkv.com/forum/viewtopic.php?p=60109)
- [MakeMKV forum Redbox thread](https://forum.makemkv.com/forum/viewtopic.php?p=68872)
- [MakeMKV forum](https://forum.makemkv.com/forum/viewtopic.php?p=68915)
- [MakeMKV forum](https://forum.makemkv.com/forum/viewtopic.php?p=68914)
- [MakeMKV forum, Feature Request – Show Duplicate Titles](https://forum.makemkv.com/forum/viewtopic.php?p=52373)
- [DOKK manpages](https://dokk.org/manpages/debian/12/libbluray-bin/bd_list_titles.1.en)
- [alioth.systems nixpkgs mirror](https://git.alioth.systems/mirrors/nixpkgs/commit/66216ea6db71c59505b1144432233f6fbb1d1561)
- [HandBrake forum](https://forum.handbrake.fr/viewtopic.php?p=108684)
- [VideoLAN forum thread](https://forum.videolan.org/viewtopic.php?p=484741)
- [Ubuntu 18.04 VLC/Blu-ray forum thread](https://forum.videolan.org/viewtopic.php?p=493255)
- [MakeMKV forum: playlist obfuscation thread](https://forum.makemkv.com/forum/viewtopic.php?p=139239)
- [MakeMKV forum: BD-J install thread](https://forum.makemkv.com/forum/viewtopic.php?p=186594)
- [HandBrakeCLI man page (Debian)](https://dyn.manpages.debian.org/testing/handbrake-cli/HandBrakeCLI.1)
- [HandBrake 1.3.0 release notes (Neowin)](https://www.neowin.net/news/handbrake-130)
- [HandBrake GitHub: libhb/scan.c](https://github.com/HandBrake/HandBrake/blob/master/libhb/scan.c)
- [AutoHandbrake GitHub](https://github.com/marxjohnson/AutoHandbrake)
- [MakeMKV forum](https://forum.makemkv.com/forum/viewtopic.php?p=82552)
- [Plex forum: BDMV play thread](https://forums.plex.tv/t/how-do-i-mak-plex-play-dbmv-folders/313948)
- [Plex support](https://support.plex.tv/?p=46272)
- [Infuse community thread](https://community.firecore.com/t/plex-infuse-bdmv/20496)
- [Plex forum: TV DVD scanner](https://forums.plex.tv/t/tv-dvd/6074)
- [Plex forum: complex naming](https://forums.plex.tv/t/complex-media-naming-organization-question/141171)
- [Jellyfin forum](https://forum.jellyfin.org/printthread.php?tid=3258)
- [MakeMKV forum: fake playlist feature request](https://forum.makemkv.com/forum/viewtopic.php?p=196100)
- [MakeMKV forum: Rick and Morty S3](https://forum.makemkv.com/forum/viewtopic.php?p=72343)
- [MakeMKV forum](https://forum.makemkv.com/forum/viewtopic.php?p=82555)
- [MakeMKV forum](https://forum.makemkv.com/forum/viewtopic.php?p=63507)
- [MakeMKV forum](https://forum.makemkv.com/forum/viewtopic.php?p=80252)
- [MakeMKV forum](https://forum.makemkv.com/forum/viewtopic.php?p=53383)
- [MakeMKV forum](https://forum.makemkv.com/forum/viewtopic.php?p=53127)
- [MakeMKV forum](https://forum.makemkv.com/forum/viewtopic.php?p=136962)
- [bluback 0.7.1 crate docs](https://docs.rs/crate/bluback/0.7.1)
- [libbluray navigation.h, code.videolan.org](https://code.videolan.org/videolan/libbluray/-/blob/8014175c0c0a450d93d710edf836ca30b5938502/src/libbdnav/navigation.c)

## FUSE adapter: mfusepy on libfuse3

> Measured on 2026-11-03 for [#129](https://github.com/suppressio/spinema/issues/129), the approach of [#7](https://github.com/suppressio/spinema/issues/7): can [mfusepy](https://github.com/mxmlnkn/mfusepy) 3.1.1 replace pyfuse3 on Linux? It is the adapter the macOS and Windows ports count on. On a Debian testing PC (Ryzen 9 5900X), libfuse 3.18.3, a fake `VirtualFile` from `tests/test_library.py` (no disc). `src/fuse_fs.py` relies on these findings.

### Takeaway

Yes: on libfuse3 mfusepy serves the files as pyfuse3 did, with nothing lost and nothing to tune. The one trap is the library it loads: with libfuse 2 also installed, mfusepy picks libfuse 2, where reads are capped at 128 KiB and come out of order. `fuse_fs.py` points it at libfuse3 (`FUSE_LIBRARY_PATH`).

### Findings

| | pyfuse3 (before) | mfusepy on libfuse3 |
|---|---|---|
| Sequential read, one reader | ~300 MB/s | ~290 MB/s |
| Largest read the kernel sends | 1 MiB | 1 MiB |
| Pipeline starts, 100 MB read in order (1 MiB and 8 MiB reads) | 1 | 1 |
| Pipeline starts, 12 jumps with 8 MiB reads | — | 12 (one per jump) |
| Two readers, two opens, backend at disc speed | in parallel | in parallel |
| One open file read by two processes at once | one after the other | one after the other |
| Who opened the file | thread id → `Tgid` in `/proc` | the same |

- **The library mfusepy loads.** On Linux it looks for libfuse 2 first (`find_library("fuse")`), libfuse3 only if 2 is missing; `FUSE_LIBRARY_PATH` overrides it. The #129 spike ran on libfuse 2.9 without knowing it: reads stuck at 128 KiB (`max_read=` ignored) and, with the default multi-threaded loop, 32 pipeline restarts on 100 MB read in order, against 2 for pyfuse3. On libfuse3 neither happens (table above).
- **Out-of-order reads are a known FUSE behaviour.** The kernel can send several reads of one file at once ([go-fuse commit](https://github.com/hanwen/go-fuse/commit/15a8bb029a4e1a51e10043c370970596b1fbb737)), and a multi-threaded file system can serve them out of order ([fuse-devel, 2011](https://sourceforge.net/p/fuse/mailman/message/27502648/)). The fix used elsewhere is to clear `FUSE_CAP_ASYNC_READ` and, for `direct_io` files like ours, `FUSE_CAP_ASYNC_DIO`: the kernel then keeps at most one pending read per file handle ([fuse_common.h](https://github.com/libfuse/libfuse/blob/master/include/fuse_common.h)). Measured with and without both: no difference at all on libfuse3, so they are left at libfuse's default, as pyfuse3 had them.
- **`direct_io` is honoured** (from the #129 spike): five identical `pread()` at one offset reached the file system 5 times out of 5 with `direct_io`, once without (the page cache answered the rest). mfusepy sets it through `raw_fi=True`.
- **Two reads of one open file wait for each other** with pyfuse3 and with mfusepy alike: it is the kernel, not the adapter. Two opens (two players, or Samba's opens) are served at once.
- **Ending.** mfusepy runs libfuse's own loop (`fuse_main_real`), which mounts, serves and unmounts; `fuse_fs.py` runs it in a thread. It ends with `fuse_exit()` plus one request to wake the loop (a lookup of a name that does not exist), and libfuse unmounts lazily: a file Samba still holds open does not stop it. Checked: `SIGTERM` and `SIGINT` still reach the program's own handlers after the mount, and the program exits cleanly with a file open.
- **Removed files.** pyfuse3 told the kernel to forget a removed file's name. mfusepy works by path, and the only call for it (`fuse_invalidate_path`) could race with libfuse freeing its tables when the file system is unmounted from outside. So nothing is invalidated: names and attributes are cached for 5 s only, less than any disc swap, and `getattr` costs a lookup in memory. A file still open keeps its own attributes (`fstat()` answers for the handle, not for the path).
- **Packaging.** Debian and Ubuntu have no `python3-mfusepy`; it is one pure-Python file (ISC license, only the standard library), vendored unchanged as `src/mfusepy.py` (sha256 `4edc270e…b9db67c7`). It needs the `fuse3` package (libfuse3), as pyfuse3 did. With pyfuse3 gone nothing imports trio any more; SPN#143 removed `python3-trio` from the package dependencies, and SPN#144 aligned the native installer and Docker image.

### Gaps

- Not yet tried with Samba and a player on real hardware, nor on Debian 13/Ubuntu 24.04 (libfuse 3.14, whose `fuse_config` layout mfusepy handles separately).
- macOS (macFUSE, FUSE-T): see *macOS port* below. Windows (WinFsp): see *Windows port* below.

### Sources

- [libfuse: include/fuse_common.h](https://github.com/libfuse/libfuse/blob/master/include/fuse_common.h) (`FUSE_CAP_ASYNC_READ`, `FUSE_CAP_ASYNC_DIO`)
- [go-fuse: SyncRead option, commit 15a8bb0](https://github.com/hanwen/go-fuse/commit/15a8bb029a4e1a51e10043c370970596b1fbb737)
- [fuse-devel mailing list, 2011-05-14: reads handled out of order](https://sourceforge.net/p/fuse/mailman/message/27502648/)
- [mfusepy on GitHub](https://github.com/mxmlnkn/mfusepy)

## Windows port: sharing, FUSE adapter, 3D audio

> Collected on 2026-11-20/21 for [#102](https://github.com/suppressio/spinema/issues/102), the approach of the Windows port ([#10](https://github.com/suppressio/spinema/issues/10)): desk research on WinFsp's and FFmpeg's source and the WinFsp maintainer's answers, then a hands-on check on a Windows 11 VM (WinFsp 2.2, Python 3.13.1, the vendored `src/mfusepy.py`, a throwaway file system; SMB reads from a Linux machine with `smbclient`, SMB3). Every Linux feature must work on Windows, with one code path where possible (*Platforms* in `AGENTS.md`). [#106](https://github.com/suppressio/spinema/issues/106), [#107](https://github.com/suppressio/spinema/issues/107) and [#192](https://github.com/suppressio/spinema/issues/192) rely on these findings.

### Takeaway

Windows serves the virtual files the Linux way, with WinFsp in place of libfuse3 and Windows' own SMB server in place of Samba. Spinema, started by the normal user and not elevated, mounts its files with mfusepy on a **folder** below a folder the installer shares once: `<install dir>\share\Disks`, shared as `Spinema`. A drive letter would not work. `direct_io` is honoured, so the loading animation → movie switch works over SMB. The 3D audio reaches ffmpeg over loopback TCP instead of a FIFO, the same code on every platform; no firewall prompt is expected (checked with Python, not yet with ffmpeg).

### Findings

| Mounted by the normal user (not elevated) | Shared by an admin with `New-SmbShare` | Read from another machine |
|---|---|---|
| Drive `S:` | fails: "the device or directory does not exist" | — |
| Folder `C:\Spinema\Disks` (WinFsp makes it a junction) | fails: "file in use by another process" | — |
| Folder below the shared parent `C:\Spinema` | OK | OK: the Windows SMB server follows the junction |
| `C:\Program Files\Spinema\share\Disks`, `share\` shared as `Spinema`, read-only | OK | OK; a write is refused (`ACCESS_DENIED`) |

- **Local mount, not UNC.** WinFsp can mount a volume as a local disk or with a UNC prefix (`-u \Server\Share`). A UNC-prefixed volume cannot be re-shared. Only a local one can go to `net share`/`NetShareAdd` ([winfsp#650](https://github.com/winfsp/winfsp/issues/650), maintainer). "Local" is about how Windows sees the volume, not about the network: the shared folder is still on the LAN.
- **Drive letters live in the session's namespace.** WinFsp defines a drive with `DefineDosDeviceW` ([mount.c](https://github.com/winfsp/winfsp/blob/master/src/dll/mount.c)); for a caller that is not LocalSystem, Windows creates it in that logon session's local DOS device namespace, and only the LocalSystem context creates a global one, which `net share` needs ([winfsp#16](https://github.com/winfsp/winfsp/issues/16), quoting Microsoft's docs). The documented way to share a drive is to run the file system as SYSTEM through WinFsp's launcher (same issue). Checked: a drive mounted by the user cannot be shared. A folder mount avoids both the drive letter and the SYSTEM service.
- **Folder mounts.** WinFsp accepts a directory as mount point (`-m MountPoint [X:|*|directory]`, [tutorial](https://github.com/winfsp/winfsp/blob/master/doc/WinFsp-Tutorial.asciidoc)). It creates the folder as a junction (`IO_REPARSE_TAG_MOUNT_POINT`) and deletes it on unmount (`DELETE_ON_CLOSE`, [mount.c](https://github.com/winfsp/winfsp/blob/master/src/dll/mount.c)). So the user needs write access to the parent folder, and the parent must not be the program folder: the installer grants the user Modify on `share\` only. Checked: the user has no write access to the program folder.
- **Elevated processes cannot enter the user's junction.** An elevated process gets "the path contains an untrusted mount point". Non-elevated processes and the SMB server go through. Spinema and the players run non-elevated, so this only affects admin tools. Checked.
- **mfusepy on WinFsp.** mfusepy loads `winfsp-<arch>.dll` from WinFsp's install folder (registry `HKLM\SOFTWARE\WinFsp\InstallDir`) and uses the FUSE 2 API outside Linux. mfusepy still calls `init_with_config()` there, with no config (`None`): what Spinema set in that config (`use_ino`, the timeouts) goes to `mfusepy.FUSE()` as mount options instead, the same on every platform. WinFsp calls it about 10 ms **before** the mount folder appears, so `fuse_fs.mount()` also waits for the folder. Checked (#106): mount, `getattr`, `readdir`, `open`, `read` work, and `fuse_exit()` ends the loop at once, also with a file open.
- **Timeouts as a mount option.** `attr_timeout=` given to `mfusepy.FUSE()` becomes `-o attr_timeout=`. WinFsp maps it to `FileInfoTimeout` (in ms, default 1000), and it discards `entry_timeout`, `kernel_cache` and the like ([fuse.c](https://github.com/winfsp/winfsp/blob/master/src/dll/fuse/fuse.c)). mfusepy passes the same option to libfuse3 too (it is not among the options it moves into the FUSE 3 config). Checked on WinFsp; on libfuse3 inferred from mfusepy's code.
- **Who owns the files.** In `getattr` a uid of 0 shows up as the SID `S-1-5-0`, -1 as "nobody" (`S-1-0-65534`). The mount option `uid=-1,gid=-1` makes them the mounting user's; libfuse3 reads the same `uid=`/`gid=` options, given the user's own ids there. Everyone may read in every case (`0444`). Checked (#106).
- **The folder after a crash.** WinFsp's junction goes away when the process is killed (`Stop-Process -Force`), and mounting on a folder that exists fails. So a `Disks` folder still there means another Spinema is running, or someone made it. Checked (#106).
- **SSDP (DLNA discovery).** Windows cannot bind a socket to the multicast address `239.255.255.250` (WinError 10049), as `ssdp.py` does on Linux: it binds to `0.0.0.0` there and joins the group the same way. Port 1900 is shared with Windows' own SSDP service, which binds to single addresses. Checked (#106): an M-SEARCH from the same machine is answered.
- **`direct_io` is honoured.** WinFsp turns `fi.direct_io` into `DisableCache` on the open file ([fuse_intf.c](https://github.com/winfsp/winfsp/blob/master/src/dll/fuse/fuse_intf.c)). Checked: one open handle, three reads at offset 0 of a `direct_io` file returned three different values, and each reached the file system. Over SMB too, each read returned new bytes. `keep_cache` is ignored, and by default WinFsp drops a file's cache when it is closed (`FlushAndPurgeOnCleanup`).
- **3D audio: loopback TCP.** On a 3D disc `disc_reader` writes Annex B video to stdout for edge264 and the audio TS to a FIFO that ffmpeg reads as a second input. There are no FIFOs on Windows. Three candidates:
  - An inherited pipe: rejected. FFmpeg's `pipe:N` takes a C runtime descriptor (`strtol` then `dup`, [file.c](https://github.com/FFmpeg/FFmpeg/blob/master/libavformat/file.c)), while Python's `subprocess` on Windows passes inherited handles, not descriptors (inferred from FFmpeg's source and Python's docs, not run). Windows would need FFmpeg's separate `handle:` protocol, so two code paths; `handle:` was added to FFmpeg on 2026-10-10 and first released in 9.1 (November 2026); older builds lack it.
  - One stream: rejected, because edge264 reads Annex B only.
  - Loopback TCP: chosen. ffmpeg reads `tcp://127.0.0.1:<port>?listen=1&listen_timeout=<ms>` ([tcp.c](https://github.com/FFmpeg/FFmpeg/blob/master/libavformat/tcp.c); option names from the source, not yet run with ffmpeg), and `disc_reader` connects with the standard `socket` module.
- **Firewall.** A process listening on `127.0.0.1` gets no Windows Firewall prompt. The control, the same process on `0.0.0.0`, gets the prompt at once. Checked with `python.exe`; ffmpeg is expected to behave the same (inferred). The DLNA server listens on the LAN, so it will get the prompt: the installer adds the rules (see the update below). Cancelling the prompt silently creates a **Block** rule (seen in the check).
- **The virus scan reads the file when it is opened.** Microsoft Defender scans every open of a file on the WinFsp volume (`RealTimeScan`, reason `OnOpen`, process `System (4)`), also over SMB, and the client's open waits for the scan. The scan reads the file start, then its end. Checked on the VM ([#212](https://github.com/suppressio/spinema/issues/212)) with `New-MpPerformanceRecording` and `Get-MpPerformanceReport`, while `smbclient` only opened a file: the scan took 3.9 s, as long as the open. The result is not cached, every open is scanned again; once the file start is in Spinema's cache the scan takes a few ms. So the first open waits for the movie at 0:00:00: on a machine slower than real time `smbclient` gave up after 20 s ([#208](https://github.com/suppressio/spinema/issues/208)). Under SMB the scan and the player both read as `System (4)`, so Spinema cannot tell them apart: the loading animation now answers every read of the file start that is not cached yet. A Defender exclusion would fix Defender only, and needs an admin. Samba on Linux has no on-access scan in front of it (inferred).

### Update (2026-12-06): the installer

Checked on the same Windows 11 VM while building the installer ([#232](https://github.com/suppressio/spinema/issues/232)), with the PC's optical drive passed through.

- **Firewall rules by program, not only by port.** An Allow rule for TCP 8201 alone did not stop the prompt when Spinema's DLNA server started: Windows asks per program. The prompt left unanswered created two *Block* rules named *Python* (TCP and UDP), and DLNA was unreachable, since a Block rule wins over any Allow rule. Rules bound to `python\python.exe` for TCP 8201 and UDP 1900 (SSDP), added before the first start: no prompt, DLNA reachable.
- **A share does not open the firewall.** `New-SmbShare` creates the share but leaves the *File and Printer Sharing* rule group (`@FirewallAPI.dll,-28502`) as it was.
- **File sharing for one profile.** `HNetCfg.FwPolicy2.EnableRuleGroup(2, '@FirewallAPI.dll,-28502', $true)` turns the group on for private networks only (profile bit 2); Windows splits rules that covered several profiles so that the public profile stays off. `IsRuleGroupEnabled(2, ...)` reads the same.
- **The firewall profile in PowerShell 5.1.** `Get-NetFirewallRule`'s `Profile` is a CIM enum: `$_.Profile -band 2` throws an invalid cast. Its text (`Private`, `Any`, `Domain, Private`...) can be matched instead.
- **libdvdcss next to `python.exe`.** libdvdread loads `libdvdcss-2.dll` with `LoadLibraryExA` and no flags, so Windows' standard search order applies, which starts from the folder of the executable: `python\`. A CSS DVD read by the normal user with MSYS2's DLL there.

### Gaps

- ffmpeg itself on Windows: the loopback listener was checked with Python, not ffmpeg.
- No 3D disc has been played on Windows yet: the drive passed through to the VM read 2D Blu-rays and a DVD (see the update above). Drive detection and the libraries were [#104](https://github.com/suppressio/spinema/issues/104), edge264 [#105](https://github.com/suppressio/spinema/issues/105), serving the files [#106](https://github.com/suppressio/spinema/issues/106).
- Why the mount folder itself cannot be shared ("file in use") is not known. The likely reason is the handle WinFsp keeps on the junction; it does not matter with a shared parent folder.

### Sources

- [WinFsp: issue #16, sharing a drive (maintainer)](https://github.com/winfsp/winfsp/issues/16)
- [WinFsp: issue #650, UNC paths cannot be shared (maintainer)](https://github.com/winfsp/winfsp/issues/650)
- [WinFsp: src/dll/mount.c](https://github.com/winfsp/winfsp/blob/master/src/dll/mount.c) (drive and directory mount points)
- [WinFsp: src/dll/fuse/fuse.c](https://github.com/winfsp/winfsp/blob/master/src/dll/fuse/fuse.c) (FUSE mount options, `FileInfoTimeout`)
- [WinFsp: src/dll/fuse/fuse_intf.c](https://github.com/winfsp/winfsp/blob/master/src/dll/fuse/fuse_intf.c) (`direct_io` → `DisableCache`)
- [WinFsp: tutorial](https://github.com/winfsp/winfsp/blob/master/doc/WinFsp-Tutorial.asciidoc) (mount point: drive or directory)
- [FFmpeg: libavformat/file.c](https://github.com/FFmpeg/FFmpeg/blob/master/libavformat/file.c) (`pipe:`, `fd:`, `handle:`)
- [FFmpeg: libavformat/tcp.c](https://github.com/FFmpeg/FFmpeg/blob/master/libavformat/tcp.c) (`listen`, `listen_timeout`)
- [Microsoft: New-MpPerformanceRecording](https://learn.microsoft.com/powershell/module/defenderperformance/new-mpperformancerecording) (Defender's scans: what, why, which process)

## macOS port: sharing and FUSE backends

> Collected on 2026-12-13 for [#95](https://github.com/suppressio/spinema/issues/95), the approach of the macOS port ([#9](https://github.com/suppressio/spinema/issues/9)): desk research on the release notes, wikis and issue trackers of macFUSE and FUSE-T, on the vendored `src/mfusepy.py`, and on Apple's forums. The desk research ran nothing on macOS; the *Hands-on check* below ran macFUSE 5.5.0 (kernel backend) on a macOS 14.8.9 virtual machine ([#290](https://github.com/suppressio/spinema/issues/290)). The VITURE 3D Player only reads SMB on port 445, so the question is how the virtual files reach it from a Mac.

### Takeaway

The question that decides the path has an answer from the hands-on check: **macOS File Sharing (Apple's own SMB server) does share a folder on a macFUSE volume**, provided the volume is mounted with `allow_other` (Spinema already passes it), and a second machine read it, seeks into a 4 GiB file included. FUSE-T is out (it does not honour `direct_io`, which the loading animation → movie switch needs, and every FUSE-T volume is a network mount); macFUSE's kernel backend is the one to use, and the vendored mfusepy mounts it unchanged. Two findings need work or a decision for the port ([#97](https://github.com/suppressio/spinema/issues/97)): `use_ino=True` with a `readdir` that returns names only lists an empty directory on macFUSE; and on one SMB handle, bytes already read keep being served after the file changes, which the loading animation → movie switch may hit. Only the VITURE 3D Player can say whether it does.

### Findings

| | macFUSE, kernel backend | macFUSE, FSKit backend | FUSE-T (NFS, SMB or FSKit) |
|---|---|---|---|
| How it mounts | kernel extension (VFS API) | user-space FSKit extension, `-o backend=fskit`; macOS 15.4+ for local volumes, macOS 26 for non-local ones (the default) | a server on loopback speaks NFSv4 or SMB3 to macOS, which mounts it as a network volume; FSKit on macOS 26+ |
| What a user must do | allow the kext; on Apple Silicon, also enable third-party kexts in Recovery Mode | install the package | install the package or `brew` |
| Shared by File Sharing | **yes** with `allow_other`, tested on macOS 14.8.9 (*Hands-on check*); before that, one indirect sign: reading a file of an rclone mount over SMB panicked macOS 14, fixed in macFUSE 4.6.0 | no source | no source |
| `direct_io` | honoured (tested on macOS 14); no `mmap`, so Preview cannot open such files | not documented | [fuse-t#96](https://github.com/macos-fuse-t/fuse-t/issues/96): `direct_io`, `max_read` and `max_readahead` do nothing; open, no answer |
| Known limits | none for this use | slower than the kernel backend; most mount options "not implemented yet"; since 5.5.0 an empty read reply becomes `EIO` | reads reach the file system out of order and in 32 KiB pieces (fuse-t#97, "a quirk of NFS" per the maintainer); stale data and size after a file changes (fuse-t#139); data corruption and kernel panics in Apple's NFS client (fuse-t#45, #109) |
| mfusepy 3.1.1 | mounts and serves unchanged (tested on macOS 14; FUSE 2) | inferred to work through libfuse 2 (macFUSE 5.2.0 mounts through `MFMount.framework` in `libfuse` too); mfusepy rejects libfuse 3 outside Linux | loads `libfuse-t.dylib` last; FUSE 2 |
| License | BSD-style; binary form bundled with commercial software needs permission | same | free for personal use, commercial license to embed |

- **Before the hands-on check the sharing evidence was thin.** macFUSE 4.6.0 lists "kernel panic on macOS 14 when a macFUSE volume is shared over SMB" ([release notes](https://github.com/macfuse/macfuse/releases/tag/macfuse-4.6.0)). The report behind it ([#982](https://github.com/macfuse/macfuse/issues/982)) says a file on an rclone mount, read over SMB, panicked the Mac; the maintainer: "SMB seems to be passing an undocumented flag to macFUSE". So Apple's SMB server did reach a macFUSE volume (inferred; the report does not say how the folder was shared). Older threads disagree: in 2012 a developer could not share a mount over SMB or AFP, in 2013 another said Apple's server "cannot be used to re-share an existing network share" (a guess), in 2014 a third shared a sub-folder over AFP, read-only in practice ([osxfuse group](https://groups.google.com/g/osxfuse-group/c/lq_6yTpMOkw)). All on OS X 10.7–10.9, with AFP; no source tests the FSKit backend or macOS 26.
- **macFUSE marks its volumes "non-local" by default**; the `local` option changes that and is documented as experimental ([mount options](https://github.com/macfuse/macfuse/wiki/Mount-Options)). The FSKit backend has `local` since 5.1.0, and 5.5.0 fixes how such volumes appear in Finder. Whether File Sharing cares is unknown.
- **FUSE-T is a network mount by design:** "converts between FUSE protocol and NFS/SMB/FSKit and let macOS mount a network volume instead of a kernel filesystem" ([README](https://github.com/macos-fuse-t/fuse-t)). Re-sharing a network volume is the case the 2013 post guesses Apple blocks; unverified. `direct_io` not working ([#96](https://github.com/macos-fuse-t/fuse-t/issues/96)) is enough to reject it: without it the loading animation → movie switch cannot work (see *Windows port* above).
- **`direct_io` under macFUSE's kernel backend** bypasses the buffer cache and disables `mmap` ([mount options](https://github.com/macfuse/macfuse/wiki/Mount-Options), [macfuse#628](https://github.com/macfuse/macfuse/issues/628)). `smbd` sees the changing bytes on a new open, but not on a handle that already read them (tested, see *Hands-on check*); a player running on the Mac itself that `mmap`s the file is not, and is not a use case here.
- **The FSKit backend and files whose size changes:** 5.5.0 "mitigates a data corruption issue in FSKit on macOS 26 and 27 by rejecting empty `FUSE_READ` replies with `EIO`… This workaround can cause read errors when a file's size changes remotely" ([release notes](https://github.com/macfuse/macfuse/releases/tag/macfuse-5.5.0)). Spinema's files change bytes (and size) between reads, so this must be tried.
- **mfusepy.** It tries `fuse4x`, `osxfuse`, `fuse`, then `fuse-t` with `find_library`; macFUSE installs `/usr/local/lib/libfuse.2.dylib`, so `fuse` finds it. It switches to its `Darwin-MacFuse` code when the library has `macfuse_version`, and refuses libfuse 3 anywhere but Linux (`fuse_fs.py` points it at libfuse 3 there). The `-o backend=fskit` option "is only supported with libfuse3" in the macFUSE 5.1.0 notes, but 5.2.0 added the mount API to `libfuse` too; unverified with mfusepy.
- **Samba on port 445 (last resort in the issue).** Since macOS Mojave a non-root process may bind a wildcard address below 1024; a single address still needs root ([Apple DTS, developer forums](https://developer.apple.com/forums/thread/674179)). Port 445 itself was not tested, and File Sharing must be off.

### Hands-on check (macOS 14.8.9, macFUSE 5.5.0, kernel backend)

Done on 2026-12-13 for [#290](https://github.com/suppressio/spinema/issues/290): the `macos-sonoma` virtual machine (macOS 14.8.9, Intel, KVM), macFUSE 5.5.0 from the official `.dmg` (its SHA-256 matched the published one), the vendored `src/mfusepy.py` unchanged, Apple's own Python 3.9.6. The file system under test is a short script, not Spinema: `small.txt`, a 4 GiB `big.bin` whose bytes depend only on the offset (any read can be verified), and `anim.bin`, which serves 1 MB of `L` for 25 s and then 5 MB of `M`, with `direct_io`. It is mounted with the options of `fuse_fs.py` (`raw_fi`, `ro`, `fsname`, `use_ino`, 1 s timeouts, `allow_other`), shared with File Sharing, and read from another machine through an SSH tunnel to port 445, with `smbclient` and the Python `smbprotocol` library.

| Check | Result | Rests on |
|---|---|---|
| macFUSE kernel backend mounts through mfusepy | yes, `mount` shows `macfuse`; reads work | verified |
| File Sharing publishes the volume | yes with `allow_other`; without it `smbd` (root) cannot enter the volume and the share is missing from the list | verified |
| Another machine lists the folder, reads `small.txt`, gets the sizes | yes | verified |
| Seeking in the 4 GiB file: 32 reads of 64 KiB (offset 0, 1 GiB + 5, 4 GiB − 64 KiB, 25 random ones), every byte checked; a read past the end is short | pass | verified |
| `direct_io`, locally: one descriptor, before and after the switch | new bytes and new `fstat` size | verified |
| `direct_io` over SMB: a new open after the switch | new size and bytes | verified |
| `direct_io` over SMB: the handle opened before the switch, 34 s later | a range it had read (offset 0): the **old** bytes; a range it had not read (500 000): new bytes; beyond the old size (1 000 000): empty | verified; that `smbd` keeps data per handle is inferred |
| `readdir` returning names only, with `use_ino=True` | an **empty** directory; fine with an `st_ino` per entry, or without `use_ino` | verified with the test file system; `Bd3dFS.readdir` did the same, fixed in [#296](https://github.com/suppressio/spinema/issues/296) (below) |
| Guest access | failed (`NT_STATUS_ACCOUNT_RESTRICTION`), also after `sysadminctl -smbGuestAccess on` and `-guestAccount on`; a user account worked | verified; cause not investigated |

What it took, for the port and its guide: allow the kext in *System Settings → Privacy & Security* (password) and reboot (Intel; Apple Silicon not tried); File Sharing's `smbd` was off until `launchctl load -w /System/Library/LaunchDaemons/com.apple.smbd.plist`; the SMB user needed an NT hash (`pwpolicy -u USER -sethashtypes SMB-NT on`, then a password reset). The File Sharing switches in System Settings do the last two; they were not used. macFUSE 5.5.0 also installs `libfuse3.dylib`; mfusepy used libfuse 2.

Limits: one macOS version (14, Intel) and the kernel backend only; a synthetic file system, not Spinema; one SMB client; no VITURE 3D Player; no throughput measured (the test file system builds its bytes in Python).

### Gaps

- **The VITURE 3D Player on the share** is untested: whether it re-reads ranges on one SMB handle (the case that stays stale) or reopens the file after a jump, and whether it can log in with a user account, since guest access failed. It needs the glasses.
- The FSKit backend (macOS 15.4+) and the `local` option could not be tried on macOS 14; nor could Apple Silicon's step of enabling third-party kexts.
- Whether the FSKit backend honours `direct_io` (`FOPEN_DIRECT_IO`), serves reads of 1 MiB and more, and survives a file that grows between reads: unknown.
- Whether libfuse 2 on macFUSE 5.x mounts with `backend=fskit` through mfusepy: unknown.
- Apple's own documentation says nothing about which volumes File Sharing accepts ([Apple: set up file sharing](https://support.apple.com/guide/mac-help/set-up-file-sharing-on-mac-mh17131/mac)); what we know comes from the reports above.

### Sources

- [macFUSE: release notes](https://github.com/macfuse/macfuse/releases) (4.6.0, 5.0.0, 5.1.0, 5.2.0, 5.3.0, 5.5.0)
- [macFUSE wiki: FUSE Backends](https://github.com/macfuse/macfuse/wiki/FUSE-Backends), [Getting Started](https://github.com/macfuse/macfuse/wiki/Getting-Started), [Mount Options](https://github.com/macfuse/macfuse/wiki/Mount-Options)
- [macFUSE: LICENSE.txt](https://github.com/macfuse/macfuse/blob/master/LICENSE.txt)
- [macfuse#982](https://github.com/macfuse/macfuse/issues/982) (panic reading a mount over SMB), [macfuse#628](https://github.com/macfuse/macfuse/issues/628) (`direct_io` and `mmap`), [macfuse#1075](https://github.com/macfuse/macfuse/issues/1075) (the maintainer on FUSE-T's design)
- [FUSE-T: README](https://github.com/macos-fuse-t/fuse-t), [licensing](https://www.fuse-t.org/)
- [fuse-t#45](https://github.com/macos-fuse-t/fuse-t/issues/45), [#96](https://github.com/macos-fuse-t/fuse-t/issues/96), [#97](https://github.com/macos-fuse-t/fuse-t/issues/97), [#109](https://github.com/macos-fuse-t/fuse-t/issues/109), [#139](https://github.com/macos-fuse-t/fuse-t/issues/139)
- [osxfuse group: samba/smb share a osxfuse mount (2012–2014)](https://groups.google.com/g/osxfuse-group/c/lq_6yTpMOkw)
- [Apple developer forums: binding on privileged ports on macOS](https://developer.apple.com/forums/thread/674179)
- [mfusepy on GitHub](https://github.com/mxmlnkn/mfusepy)


## macOS drive events: DiskArbitration

> Recorded on 2026-12-13 for [#294](https://github.com/suppressio/spinema/issues/294) on the `macos-sonoma` virtual machine (macOS 14.8.9, Intel) with a **virtual USB optical drive** (QEMU CD-ROM) and a small UDF image: no real drive, no Blu-ray drive.

A drive's disc is not a device until it is in: macOS creates `/dev/diskN` when a disc appears and removes it when it goes, and `diskutil`, `drutil` and `system_profiler` list nothing for an empty drive. So Spinema learns about discs from DiskArbitration (`DARegisterDiskAppearedCallback`, `DARegisterDiskDisappearedCallback`, through `ctypes`) and about empty drives from IOKit.

| Observed (macOS 14.8.9) | Rests on |
|---|---|
| A disc appears as a disk with `DAMediaKind = IOCDMedia` (DVD: `IODVDMedia`, Blu-ray: `IOBDMedia`, the last two expected, not seen), `DAMediaWhole = 1`, `DAMediaRemovable = 1`; its partitions, hard disks and USB sticks (`IOMedia`) are other disks | verified for the CD kind |
| `DADevicePath` of the disc is the IOKit path of the drive (`IOService:/…/IODVDServices`), the same string `IORegistryEntryGetPath` gives for the drive, which exists with no disc in it | verified |
| The drive's IOKit entry has a `Device Characteristics` dictionary with `Vendor Name` and `Product Name` (`QEMU`, `QEMU CD-ROM` for a virtual USB drive), read with a disc in (not tried on the empty drive); Spinema shows a drive by them (#311) | verified (macOS 14.8.9 VM, virtual drive only) |
| `DiskArbitration` reports every disk already present when the callbacks are registered, then each change | verified |
| `diskutil eject` (Spinema's eject) gives a `DISAPPEARED` with the description still readable; the disc coming back gives an `APPEARED` | verified |
| A DVD drive is an `IODVDServices` and **not** an `IOCDServices`: one IOKit match per class (CD, DVD, BD) is needed | verified for DVD; BD is expected to be `IOBDServices`, not seen |
| The virtual drive did not tell macOS when the host removed or swapped the image: no event, no change in `diskutil`. That is the emulation, not DiskArbitration | verified; so an eject or swap done by hand on a real drive is **untested** |

The watcher wakes on these events and then asks `drive_status()` once, which reads what the events said; an event is believed at once (`gone_after = 1`), where a timer needs two "no disc" answers in a row. Each disc put in counts one more `media_generation()`, so a swap with no "gone" between is seen.


## Linux drive events: udev

> Recorded on 2026-12-20 for [#292](https://github.com/suppressio/spinema/issues/292) on a Debian testing PC with three optical drives (`/dev/sr0`-`sr2`), udev from systemd. The event path below is read from the kernel and libudev documentation and checked against fakes in the unit tests; a disc put in or taken out by hand while Spinema waited was **not** run in this session.

On Linux the watcher used to ask every drive for its state every 3 s (`CDROM_DRIVE_STATUS`). It now sleeps on udev instead and asks the drive once per event, as macOS does with DiskArbitration.

| Observed / relied on | Rests on |
|---|---|
| The kernel checks a removable drive for a disc by itself and sends a `change` uevent with `DISK_MEDIA_CHANGE=1` when it finds one put in or taken out. How often: the drive's `events_poll_msecs`, or when that is `-1` the block module's `events_dfl_poll_msecs`. On that PC: `-1` for each drive, default `2000` ms, `events` = `media_change eject_request` | values: verified (`/sys/class/block/srN/`, `/sys/module/block/parameters/`); the uevent: kernel documentation (`block/disk-events.c`), not observed here |
| With polling at `0` the kernel does not look by itself, so no event would come for a disc put in by hand: `drive_events()` then keeps the 3 s timer and logs why | inferred from the above |
| udev's daemon passes each kernel event on, after its rules, on the `udev` netlink source; `libudev` reads it (`udev_monitor_new_from_netlink`, filter on subsystem `block`, the monitor's file descriptor in `select`). libudev is called through `ctypes`: `libudev.so.1` is part of every system with udev, `pyudev` would be one more package for users | libudev API (`libudev(3)`); the reader thread checked with a fake libudev over a pipe |
| No udev daemon (no `/run/udev/control`, as in a container), no `libudev.so.1`, or polling off: the log says which, and the watcher asks the drive every 3 s as before | unit tests |
| The reader thread dying later (an error from libudev): every watcher is woken, and from then on asks every 3 s, with two "no disc" answers for an eject | unit test |

An event is believed at once (`gone_after = 1`). A drive that answers "not ready" (a disc spinning up after the event, #282) is asked again after 3 s: no event says when it is ready.

### Gaps

- A real insert, eject, tray-menu eject and swap with Spinema running: for a person on real hardware (checklist in the PR).
- Distributions that leave `events_dfl_poll_msecs` at `0` with no udev rule setting it per drive fall back to the timer: which distributions do so was not surveyed.


## Windows drive events: WM_DEVICECHANGE

> Recorded on 2026-12-20 for [#293](https://github.com/suppressio/spinema/issues/293) on the `win11` virtual machine (Windows 11, Python 3.13) with that PC's drive passed through as `E:`. No disc was put in or taken out by hand.

On Windows the watcher used to ask the drive every 3 s (`IOCTL_STORAGE_CHECK_VERIFY`). It now sleeps until Windows says that a volume arrived or went, and asks the drive once per message.

| Observed / relied on | Rests on |
|---|---|
| A disc put in or taken out is a `WM_DEVICECHANGE` with `DBT_DEVICEARRIVAL` / `DBT_DEVICEREMOVECOMPLETE` and a `DEV_BROADCAST_VOLUME` (`dbcv_unitmask`: one bit per drive letter, `DBTF_MEDIA` set) | Win32 documentation (`DEV_BROADCAST_VOLUME`); a real disc not tried |
| Windows broadcasts volume messages to top-level windows only, not to message-only windows (`HWND_MESSAGE`), so Spinema keeps a hidden top-level window, never shown, with its message loop in a thread of its own | Win32 documentation |
| The hidden window, created from `pythonw` (no console) in the user's interactive session, receives a real system broadcast: `subst X:` and `subst X: /d` run in that session woke the watcher of `X:` once each | verified on the VM (scheduled task, interactive, limited rights) |
| A `WM_DEVICECHANGE` for `F:` does not wake the watcher of `E:`; arrival and removal for `E:` both do | verified on the VM, and in the Windows CI test |
| A broadcast from another logon session (a `subst` run over SSH) does not reach the window: drive letters and their messages belong to one session. Spinema runs in the user's session (the tray's child), where the drive's messages arrive | verified on the VM |
| The window cannot be created, or its message loop ends: the log says so and the watcher asks every 3 s, as before | unit tests |

### Gaps

- A real disc put in, taken out, ejected from the tray menu and swapped on Windows: for a person on real hardware (checklist in the PR).


## macOS disc libraries: MakeMKV, Homebrew, raw device

> Recorded on 2026-12-13 for [#295](https://github.com/suppressio/spinema/issues/295) on the `macos-sonoma` virtual machine (macOS 14.8.9, Intel, Python 3.9 from the Command Line Tools), with MakeMKV 2.1.0 for macOS and a virtual DVD.

| Observed (macOS 14.8.9) | Rests on |
|---|---|
| The MakeMKV 2.1.0 disk image holds `MakeMKV.app/Contents/lib/libmmbd_new.dylib` (x86_64 and arm64, macOS 10.10 and later) and `libmmbd_old.dylib` (i386 and x86_64, 10.7 and later). There is **no** `libmmbd.dylib`; both files have the install name `libmmbd.dylib` and export the `aacs_*` and `bdplus_*` functions of libaacs and libbdplus | verified (`lipo`, `otool`, `nm`) |
| `dlopen("libmmbd.dylib")` fails until `libmmbd_new.dylib` is loaded by its full path; after that the short name resolves. This is what libbluray does when libaacs has no key (`dlopen("libmmbd.dylib")`), so `load_makemkv()` loads the bundle file first, as it does on Windows | verified (`ctypes.CDLL`); that libbluray's own `dlopen` then succeeds is inferred from the same call |
| Only `libmmbd_new` runs on Apple Silicon (it has an arm64 slice); `libmmbd_old` is the fallback for Intel Macs older than 10.10 | inferred from `lipo -info` |
| `DYLD_FALLBACK_LIBRARY_PATH` set from Python with `os.environ` after the process started does **not** change what `dlopen` finds; set before the process starts (`VAR=… python3 …`) it does | verified |
| A library loaded by its absolute path is not found afterwards by a different short name; only a file whose install name is that short name resolves, so Homebrew's `libaacs.0.dylib` cannot be preloaded under another name | verified |
| `/opt/homebrew/lib` (Apple Silicon Homebrew) is not on dyld's default fallback list (`$HOME/lib:/usr/local/lib:/usr/lib`), and `ctypes.util.find_library` does not search it | dyld's default list: Apple `dyld(1)`, not run here; `/opt/homebrew/lib` absent from `find_library`: inferred from its search list; the VM is Intel, so no Apple Silicon Homebrew was seen |
| A DVD in the virtual drive is `DAMediaKind = IODVDMedia` with BSD name `disk3`; `/dev/disk3` is a block device and `/dev/rdisk3` a character device. Reading 600 MB with `dd bs=1m` (as root): **48 s (13 MB/s) from `/dev/disk3`, 0.3 s (1.9 GB/s) from `/dev/rdisk3`**; a 1000-byte read from the raw device returns 0 bytes (it takes whole sectors only), the block device accepts it | verified (two runs each; the virtual drive is emulated, so the ratio is large and the absolute numbers mean little) |
| `/dev/disk3` and `/dev/rdisk3` (the disc) are `root:operator`, mode `0440`; the system disk's `/dev/disk0` is `root:operator` too, mode `0640`; the test user (an administrator, not in `operator`) gets `Permission denied` | verified |
| With the user added to `operator` (`sudo dseditgroup -o edit -a tester -t user operator`, then a new login) the same user reads 300 MB from `/dev/rdisk5` in 0.18 s with no root, and `ensure_readable()` passes; removed again afterwards | verified |
| A disk image attached by the user (`hdiutil attach`) is `user:staff` from the attach, before any mount: a mounted disc's node going to the user is therefore **not** shown by it. The virtual drive's disc cannot be mounted at all (`mount_udf`: `ReadTrackInfo` fails, `Content: None`), so whether macOS hands a real disc's node to the user who has it mounted could not be tried | verified (what was tried); the expected behaviour is unverified |

What the code does with it:

- **MakeMKV**: `_makemkv_library()` looks in `/Applications/MakeMKV.app/Contents/lib` and `~/Applications/MakeMKV.app/Contents/lib` for `libmmbd_new.dylib`, then `libmmbd_old.dylib`. `has_library("mmbd")` is that lookup, and `load_makemkv()` loads the file before libbluray's MakeMKV attempt, so a disc libaacs opens never touches MakeMKV.
- **Homebrew**: `load_library` also tries `/opt/homebrew/lib/` and `/usr/local/lib/` by full path. Libraries that libbluray and libdvdread load by themselves (libaacs, libbdplus, libdvdcss) need dyld to search that folder, and dyld reads its variable only at start: `relaunch_with_library_path()` starts the program again once with `DYLD_FALLBACK_LIBRARY_PATH` = `/opt/homebrew/lib` + dyld's own defaults + what the user had set (the variable *replaces* the defaults, so they are written out). The pipeline processes inherit it. A marker variable, `SPINEMA_RELAUNCHED`, stops a second restart.
- **DVD**: `disc_path()` gives `/dev/rdiskN` for a DVD (class `IODVDMedia`) and `/dev/diskN` otherwise. libdvdread and libdvdcss read in whole sectors, which the raw device needs. A raw node is a character device, so `is_disc_device()` accepts it where the code took only block devices (`sources.py`, `bd3d_fs.py`). `eject()` sends the block device to `diskutil eject`; a `/dev/diskN` or `/dev/rdiskN` the tracker does not know goes as given (whether `diskutil` takes a raw node: not tried).
- **After the restart**: if the marker is set and `DYLD_FALLBACK_LIBRARY_PATH` is gone, dyld dropped it (a protected or hardened interpreter) and a warning says so; there is no loop. A failed `execve` is warned about and the program goes on without it. Both warnings come before logging is set up, so they are bare lines on stderr, not in the log file.

### Gaps

- libaacs and libdvdcss from Homebrew, and the decryption of a real disc, were not run: the VM has no Homebrew and no real disc. Not planned: the maintainer has no Mac or Blu-ray drive ([#297](https://github.com/suppressio/spinema/issues/297), rejected); if you try it on a Mac, please open an issue with what you saw.
- libmmbd on Apple Silicon: only the file's architectures were read. `libmmbd_old` is not a retry: the first file found is the one loaded.
- The restart was tried only with the Command Line Tools Python 3.9; Spinema needs 3.12 (Homebrew or python.org), whose hardened-runtime handling of `DYLD_*` was not tried (same: [#297](https://github.com/suppressio/spinema/issues/297), rejected).
- **Who can read the node.** `ensure_readable()` (called before a disc is opened) asks `diskutil mount` as the user when the node is not readable, waits two seconds for the owner to change, and otherwise fails with a message that names the node's owner and mode (the ways out are in the log): let the desktop mount the disc, join `operator` (which can read every raw disk, the system disk included: `/dev/disk0` is `root:operator` `0640`), or run as root. The membership route is verified (above); that a mount by the logged-in user hands the node over is not, and neither is a real drive's default ownership ([#297](https://github.com/suppressio/spinema/issues/297), rejected: open an issue if you try it). The message is reported in the status file, so the tray shows it.
- A BDMV or AVCHD structure burned on a DVD is `IODVDMedia` too, so libbluray would be handed the raw device: not tried. `open_disc` tries libbluray first on every disc, so each DVD makes one libbluray attempt on the raw node before the DVD reader; an error there only falls through.
- No libdvdread or Python read through `/dev/rdiskN` was run (the user cannot open the node, above); only `dd` was. `dvd.video_ts_sizes()` reads ISO9660 directory records with `read(length)`, which works on the raw node only if each length is a multiple of 512 or 2048 (inferred from the format, not run).
- Whether MakeMKV's Mac library needs the MakeMKV app to be registered (a beta key) to decrypt: the Linux and Windows libraries do, and the same is expected here (unverified; the key is the user's).


## macOS FUSE adapter on macFUSE

> Recorded on 2026-12-13 for [#296](https://github.com/suppressio/spinema/issues/296) on the `macos-sonoma` virtual machine (macOS 14.8.9, Intel), macFUSE 5.5.0 (kernel backend), Python 3.12.8 from python.org, Spinema's own `Bd3dFS` and `fuse_fs.mount()` over a tree with a 1 GiB file whose bytes depend only on the offset, shared with File Sharing and read from another machine.

| Observed (macOS 14.8.9, macFUSE 5.5.0) | Rests on |
|---|---|
| `fuse_fs.mount()` mounts on macFUSE through the vendored mfusepy with the options Spinema passes everywhere (`ro`, `allow_other`, `use_ino`, `entry_timeout`, `attr_timeout`, `uid`, `gid`, `fsname`); no library path is needed (mfusepy loads `/usr/local/lib/libfuse.2.dylib`) | verified |
| With `readdir` returning an `st_ino` per entry the folders list their files; this is the fix of #290's finding | verified |
| Listing, sizes, a 19-byte file, 26 seeks of 64 KiB (every byte checked, first and last block included) and a read past the end, through File Sharing (SMB), from another machine; 256 MiB sequential at 142 MB/s | verified |
| `fuse_exit` plus a lookup of a missing name (what Linux and Windows need to end the loop): the lookup returned after **120 s**, and `os.path.ismount()` on the mount point blocked meanwhile | verified |
| `umount` of the volume, with the loop still running: the loop ends in 0.0 s, with or without `-f`; after `fuse_exit`, `umount -f` **hung** (over 60 s) | verified (three runs; the cause, that the daemon no longer answers with the exit flag set, is inferred) |
| `fuse_fs.unmount()` itself (the macOS branch, with its thread join) on the VM: volume gone in 0.0 s; mounted again and `force_unmount()` (`umount -f`): gone, loop thread ended | verified |
| macFUSE prints `fuse: forking a threaded process is unsafe` and Objective-C duplicate-class warnings on stderr when it mounts | verified, harmless |

What the code does: `readdir` returns `(name, attributes, 0)` for every entry, `.` and `..` included, on every platform. The default mount point on macOS is `~/Spinema/Disks` (`/srv` cannot exist on the read-only system volume and a mount point must be a folder the user owns). `fuse_library()` is `None` on macOS, as on Windows. `unmount()` unmounts the volume with `umount -f` on macOS and sends no wake-up request. `fuse_install_hint()` names macFUSE and the approval of its system extension.

### Gaps

- `direct_io` through Spinema's `open()` on a growing file over SMB was not run again here; it was verified at the macFUSE level in the check above (#290).
- Apple Silicon, the FSKit backend and macOS 15 and later: not tried.
- **WinFsp:** the listing now carries a real mode and inode per entry (mfusepy passes only `st_mode` and `st_ino` to the filler; before, both were 0). That is expected to be harmless or better there, and it was not run on Windows.
- `umount -f` is given 30 s; a longer hang is cut, and the loop thread may then outlive it.
- Starting the whole program (`bd3d_fs.py` with a disc) on macOS, and its shutdown with Ctrl+C: only the file system and its unmount were run. The libraries and drive events are in other sub-issues of #97.


## macOS: building edge264

> Recorded on 2026-12-19 for [#98](https://github.com/suppressio/spinema/issues/98) on the `macos-sonoma` virtual machine (macOS 14.8.9, Intel Haswell under KVM, 8 cores), with edge264-mvc v2026.10.19 (commit `f181792`, the one `scripts/install.sh` pins) and Apple clang 16.0.0 from the Command Line Tools. No real Mac and no Apple Silicon: those are [#308](https://github.com/suppressio/spinema/issues/308).

| Observed | Rests on |
|---|---|
| edge264 builds with the Command Line Tools clang and its own `Makefile`, no other tool: `make -j8 CC=clang` (no Homebrew, no CMake). It gives `edge264mvc_test` and `libedge264mvc.2.dylib`; the program finds the library through `@rpath`, i.e. next to itself, so the two files must be installed in the same folder, as on Linux | verified (`make`, `otool -L`, `edge264mvc_test -h`) |
| Frame-identical output to Linux on edge264-mvc's own test streams: `make check-conformance` passes **151/151** conformance fixtures (the JVT conformance streams, MVC ones included, against the per-view hashes in the repository's manifest) in each of its five passes (single thread, paced, 8 threads, automatic threads, trace on), and 24/24 liveness fixtures. The same commit built with GCC on Linux (Debian testing, x86-64) gives the same result | verified (both runs on 2026-12-19) |
| Frame-identical output to Linux on a real 3D disc: the decoder input of `test_decoded_3d_frames` (12 MB of *Mad Max: Fury Road* 3D from 50% of the movie, made on Linux from the disc in the drive) decoded on the VM gives a 3840×1080 stream whose first 48 frames have the same framemd5 as the reference recorded on Linux (the test's SHA-256 of the 48 hashes, `37d80afd…`). The same input decoded on Linux gives the same value | verified (input made and hashed on Linux, decoded on the VM, same input SHA-256 on both sides) |

### Gaps

- **The integration tests themselves were not run on macOS:** the drive is on the Linux host, so the disc's decoder input was made there and only edge264 ran on the VM. One disc (*Mad Max: Fury Road*), one position.
- **Apple Silicon:** the ARM code path (NEON), its speed and its output were not run: no Apple hardware. They are [#308](https://github.com/suppressio/spinema/issues/308), on a real Mac. MVC decoding must stay above about 1.5× real time there.
- **Speed:** a speed measured under KVM on an emulated CPU is not a Mac figure, so none is reported.
- The installer that will run this build, `install-macos.sh`, is [#101](https://github.com/suppressio/spinema/issues/101).

---

## Title selection: the clues, measured

> Measured on 2026-12-27 for #353, on the data TheDiscDB publishes ([TheDiscDb/data](https://github.com/TheDiscDb/data), MIT). It describes `src/title_choice.py`.

### Takeaway

Nothing on a DVD or a Blu-ray says whether a title is the movie, an episode or a bonus. What tells them apart best is not the length, but what the titles play and which tracks they have. The same rule works on both kinds of disc.

### The data

TheDiscDB holds, for each disc, every title with its duration, clips, audio languages and subtitles, and the role people gave it (movie, episode, extra...). 7,360 different discs could be judged: 5,602 Blu-rays (4K included) and 1,758 DVDs. The rule was written on half of them, by film or show, then corrected on a quarter; the last quarter was kept for the check below. One choice was made after looking at it: how to recognise the fake titles of a copy protection, because a first attempt lost 30 more episodes there. TheDiscDB is only the yardstick here: the rule reads the disc alone.

### The clues, strongest first

1. **A play-all lists the episodes.** Where one plays two or more titles of the disc, all its parts are episodes on 216 of 220 Blu-rays and 147 of 154 DVDs of a series, whatever their length. One series disc in five has one on Blu-ray, two in five on DVD. Without this clue the series discs that are right go from 89% to 68% on Blu-ray and from 88% to 44% on DVD: the play-all itself passes for the movie.
2. **A bonus has fewer tracks.** Of 164 bonuses at least half as long as the Blu-ray movie next to them, 138 have fewer subtitles than it. Without this clue the Blu-ray movies that are right go from 96% to 89%, and the series from 89% to 84%.
3. **The length comes last.** The usual length is that of the title in the middle of the disc's running time: the movie among its bonuses, an episode among the others. The exact thresholds matter little: each one was moved both ways, by a quarter to a half or more, and the result changed by less than three points. A title needs 10 minutes to be looked at, not 20 as before: 4% of the episodes last 10 to 15.

### Result on the quarter kept aside

A disc is right when every episode is offered and nothing else is taken for one, or when the movie is offered alone.

| Discs | Before | Now |
|---|---|---|
| Blu-ray series (674) | 66.9% | 83.5% |
| DVD series (412) | 88.6% | 91.3% |
| Blu-ray movies (735) | 93.5% | 95.2% |
| DVD movies (144) | 81.9% | 91.7% |

Episodes lost: from 791 to 187 of 3,742 on Blu-ray, from 107 to 60 of 1,850 on DVD.

### What still fails

- A bonus as long as an episode with the same tracks, or a second version of an episode (extended, broadcast, with commentary): none of these clues tells it apart.
- A disc with a single episode and long bonuses: on DVD it is right a little less often than before (23 of 28 discs, it was 25).
- Fake titles with every clip once, in another order. Those with some clips missing or repeated are recognised, on simulated discs only: the data has no protected disc with its fake titles marked.

### Gaps

- The data gives no in and out times for the clips, and no sectors for a DVD: a play-all on DVD was recognised by its length, equal or close to the sum of its episodes. The program reads the real cells.
- "Before" on Blu-ray is a copy of the rules of `all_on()` run on the same data, not the program on the real discs. 3D discs were judged without the 3D rules.
