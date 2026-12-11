import SwiftUI
import Photos
import PhotosUI
import AVKit
import UniformTypeIdentifiers

@main
struct live_pair_app: App {
    var body: some Scene {
        WindowGroup { main_view() }
    }
}

enum palette {
    static let bg = _00010_color(0x0E0C08)
    static let card = _00010_color(0x17130C)
    static let line = _00010_color(0x3A2F18)
    static let gold = _00010_color(0xD9B45A)
    static let gold_dim = _00010_color(0x8A6A1F)
    static let text = _00010_color(0xEDE4CF)
    static let muted = _00010_color(0x9C8D6C)
    static let red = _00010_color(0xC8553D)
}

func _00010_color(_ hex: UInt32) -> Color {
    Color(red: Double((hex >> 16) & 0xFF) / 255, green: Double((hex >> 8) & 0xFF) / 255, blue: Double(hex & 0xFF) / 255)
}

func _00011_mono(_ size: CGFloat) -> Font { .custom("SpaceMono-Regular", size: size) }
func _00012_mono_bold(_ size: CGFloat) -> Font { .custom("SpaceMono-Bold", size: size) }
func _00013_icon(_ size: CGFloat) -> Font { .custom("FontAwesome6Free-Solid", size: size) }

enum glyph {
    static let link = "\u{f0c1}"
    static let folder = "\u{f07c}"
    static let check = "\u{f00c}"
    static let xmark = "\u{f00d}"
    static let warn = "\u{f06a}"
    static let spin = "\u{f1ce}"
    static let image = "\u{f03e}"
    static let film = "\u{f008}"
    static let bolt = "\u{f0e7}"
    static let photos = "\u{f302}"
}

struct log_entry: Identifiable {
    let id = UUID()
    let ok: Bool
    let title: String
    let detail: String
}

struct spinner_view: View {
    @State private var turning = false
    var body: some View {
        Text(glyph.spin)
            .font(_00013_icon(16))
            .rotationEffect(.degrees(turning ? 360 : 0))
            .animation(.linear(duration: 1).repeatForever(autoreverses: false), value: turning)
            .onAppear { turning = true }
    }
}

struct picked_movie: Transferable {
    let url: URL
    static var transferRepresentation: some TransferRepresentation {
        FileRepresentation(contentType: .movie) { movie in
            SentTransferredFile(movie.url)
        } importing: { received in
            let ext = received.file.pathExtension.isEmpty ? "mov" : received.file.pathExtension
            let dst = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString + "." + ext)
            try FileManager.default.copyItem(at: received.file, to: dst)
            return picked_movie(url: dst)
        }
    }
}

enum app_tab {
    case make
    case pair
}

struct main_view: View {
    @State private var tab = app_tab.make
    @State private var picking = false
    @State private var picking_video = false
    @State private var busy = false
    @State private var entries: [log_entry] = []
    @State private var photo_item: PhotosPickerItem?
    @State private var video_url: URL?
    @State private var video_seconds = 0.0
    @State private var start = 0.0
    @State private var length = 3.0
    @State private var shape = maker_shape.screen
    @State private var player = AVPlayer()
    @State private var stage = ""

    var body: some View {
        ZStack {
            palette.bg.ignoresSafeArea()
            VStack(spacing: 16) {
                _00020_header()
                _00030_tabs()
                ScrollView {
                    VStack(spacing: 16) {
                        if tab == .make {
                            _00040_make_panel()
                                .fileImporter(isPresented: $picking_video, allowedContentTypes: [.movie], allowsMultipleSelection: false) { result in
                                    if case .success(let urls) = result, let url = urls.first {
                                        Task { await _00050_load_file(url) }
                                    }
                                }
                        } else {
                            _00021_pick_button()
                                .fileImporter(isPresented: $picking, allowedContentTypes: [.image, .movie], allowsMultipleSelection: true) { result in
                                    switch result {
                                    case .success(let urls):
                                        Task { await _00001_import(urls) }
                                    case .failure(let error):
                                        entries.insert(log_entry(ok: false, title: "PICKER", detail: error.localizedDescription), at: 0)
                                    }
                                }
                            _00022_hint()
                        }
                        _00023_results()
                    }
                    .padding(2)
                }
                _00024_footer()
            }
            .padding(.horizontal, 24)
            .padding(.top, 8)
            .padding(.bottom, 8)
        }
        .preferredColorScheme(.dark)
        .onChange(of: photo_item) { item in
            guard let item else { return }
            Task { await _00052_load_photo_item(item) }
        }
    }

    func _00030_tabs() -> some View {
        HStack(spacing: 8) {
            _00031_chip("MAKE", selected: tab == .make) { tab = .make }
            _00031_chip("IMPORT PAIR", selected: tab == .pair) { tab = .pair }
        }
    }

    func _00031_chip(_ label: String, selected: Bool, action: @escaping () -> Void) -> some View {
        Button(action: action) {
            Text(label)
                .font(_00012_mono_bold(12))
                .tracking(2)
                .foregroundStyle(selected ? palette.bg : palette.gold)
                .frame(maxWidth: .infinity)
                .frame(height: 36)
                .background(selected ? palette.gold : palette.card)
                .overlay(Rectangle().stroke(selected ? palette.gold : palette.line, lineWidth: 2))
        }
        .buttonStyle(.plain)
        .disabled(busy)
    }

    func _00040_make_panel() -> some View {
        VStack(spacing: 16) {
            HStack(spacing: 8) {
                PhotosPicker(selection: $photo_item, matching: .videos) {
                    _00041_outline_label(glyph.photos, "FROM PHOTOS")
                }
                .buttonStyle(.plain)
                .disabled(busy)
                Button { picking_video = true } label: {
                    _00041_outline_label(glyph.folder, "FROM FILES")
                }
                .buttonStyle(.plain)
                .disabled(busy)
            }
            if video_url != nil {
                VideoPlayer(player: player)
                    .frame(height: 360)
                    .background(palette.card)
                    .overlay(Rectangle().stroke(palette.line, lineWidth: 2))
                _00042_start_slider()
                VStack(alignment: .leading, spacing: 8) {
                    _00043_label("LENGTH")
                    HStack(spacing: 8) {
                        ForEach([1.5, 2.0, 3.0], id: \.self) { value in
                            _00031_chip(value == 1.5 ? "1.5S" : "\(Int(value))S", selected: length == value) {
                                length = value
                                _00044_clamp_start()
                            }
                            .disabled(video_seconds < value)
                        }
                    }
                }
                VStack(alignment: .leading, spacing: 8) {
                    _00043_label("SHAPE")
                    HStack(spacing: 8) {
                        _00031_chip("SCREEN", selected: shape == .screen) { shape = .screen }
                        _00031_chip("9:16", selected: shape == .nine_sixteen) { shape = .nine_sixteen }
                        _00031_chip("KEEP", selected: shape == .keep) { shape = .keep }
                    }
                }
                if busy && !stage.isEmpty {
                    Text(stage)
                        .font(_00011_mono(12))
                        .foregroundStyle(palette.muted)
                        .frame(maxWidth: .infinity)
                }
                Button { Task { await _00060_make() } } label: {
                    HStack(spacing: 12) {
                        if busy {
                            spinner_view()
                        } else {
                            Text(glyph.bolt).font(_00013_icon(16))
                        }
                        Text(busy ? "MAKING" : "MAKE LIVE PHOTO")
                            .font(_00012_mono_bold(16))
                            .tracking(2)
                    }
                    .foregroundStyle(palette.bg)
                    .frame(maxWidth: .infinity)
                    .frame(height: 56)
                    .background(busy ? palette.gold_dim : palette.gold)
                }
                .buttonStyle(.plain)
                .disabled(busy)
            } else {
                Text("pick a video. the lock screen plays 3s at most, calm motion works best.")
                    .font(_00011_mono(12))
                    .foregroundStyle(palette.muted)
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .padding(16)
                    .background(palette.card)
                    .overlay(Rectangle().stroke(palette.line, lineWidth: 2))
            }
        }
    }

    func _00041_outline_label(_ icon: String, _ label: String) -> some View {
        HStack(spacing: 8) {
            Text(icon).font(_00013_icon(14))
            Text(label).font(_00012_mono_bold(12)).tracking(1)
        }
        .foregroundStyle(palette.gold)
        .frame(maxWidth: .infinity)
        .frame(height: 48)
        .background(palette.card)
        .overlay(Rectangle().stroke(palette.gold, lineWidth: 2))
    }

    func _00042_start_slider() -> some View {
        VStack(alignment: .leading, spacing: 8) {
            HStack {
                _00043_label("START")
                Spacer()
                Text(String(format: "%.2fs \u{2192} %.2fs", start, min(video_seconds, start + length)))
                    .font(_00011_mono(12))
                    .foregroundStyle(palette.text)
            }
            Slider(value: $start, in: 0...max(0.01, video_seconds - length), onEditingChanged: { editing in
                if !editing { _00045_preview_seek() }
            })
            .tint(palette.gold)
            .disabled(busy || video_seconds <= length)
        }
    }

    func _00043_label(_ text: String) -> some View {
        Text(text)
            .font(_00012_mono_bold(11))
            .tracking(2)
            .foregroundStyle(palette.muted)
    }

    func _00044_clamp_start() {
        start = max(0, min(start, video_seconds - length))
        _00045_preview_seek()
    }

    func _00045_preview_seek() {
        player.seek(to: CMTime(seconds: start, preferredTimescale: 600), toleranceBefore: .zero, toleranceAfter: .zero)
    }

    @MainActor
    func _00050_load_file(_ url: URL) async {
        let scoped = url.startAccessingSecurityScopedResource()
        defer { if scoped { url.stopAccessingSecurityScopedResource() } }
        let ext = url.pathExtension.isEmpty ? "mov" : url.pathExtension
        let dst = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString + "." + ext)
        do {
            try FileManager.default.copyItem(at: url, to: dst)
            await _00051_use_video(dst)
        } catch {
            entries.insert(log_entry(ok: false, title: "READ FAILED", detail: error.localizedDescription), at: 0)
        }
    }

    @MainActor
    func _00051_use_video(_ url: URL) async {
        let seconds = (try? await AVURLAsset(url: url).load(.duration).seconds) ?? 0
        guard seconds > 1.5 else {
            entries.insert(log_entry(ok: false, title: "VIDEO", detail: "could not read the video length"), at: 0)
            return
        }
        video_url = url
        video_seconds = seconds
        length = seconds >= 3 ? 3 : (seconds >= 2 ? 2 : 1.5)
        start = max(0, (seconds - length) / 2)
        player.replaceCurrentItem(with: AVPlayerItem(url: url))
        _00045_preview_seek()
    }

    @MainActor
    func _00052_load_photo_item(_ item: PhotosPickerItem) async {
        do {
            if let movie = try await item.loadTransferable(type: picked_movie.self) {
                await _00051_use_video(movie.url)
            } else {
                entries.insert(log_entry(ok: false, title: "PHOTOS", detail: "that item is not a video"), at: 0)
            }
        } catch {
            entries.insert(log_entry(ok: false, title: "PHOTOS", detail: error.localizedDescription), at: 0)
        }
    }

    @MainActor
    func _00060_make() async {
        guard let url = video_url else { return }
        busy = true
        stage = "asking for Photos access"
        defer { busy = false; stage = "" }
        player.pause()
        let status = await PHPhotoLibrary.requestAuthorization(for: .addOnly)
        guard status == .authorized || status == .limited else {
            entries.insert(log_entry(ok: false, title: "NO ACCESS", detail: "allow Photos in Settings > Live Pair"), at: 0)
            return
        }
        let chosen_start = start
        let chosen_length = length
        let chosen_shape = shape
        do {
            let report: @Sendable (String) -> Void = { text in
                Task { @MainActor in stage = text }
            }
            let result = try await Task.detached(priority: .userInitiated) {
                try await live_maker._00100_make(video: url, start: chosen_start, length: chosen_length,
                                                 shape: chosen_shape, report: report)
            }.value
            stage = "saving to Photos"
            try await _00004_save(still: result.still, movie: result.movie)
            let detail = String(format: "%.2fs, %ldx%ld, saved to Photos", result.seconds, Int(result.size.width), Int(result.size.height))
            entries.insert(log_entry(ok: true, title: "LIVE PHOTO", detail: detail), at: 0)
        } catch {
            let ns = error as NSError
            let detail = error is maker_error ? error.localizedDescription : "\(ns.domain) \(ns.code): \(ns.localizedDescription)"
            entries.insert(log_entry(ok: false, title: "MAKE FAILED", detail: detail), at: 0)
        }
    }

    func _00020_header() -> some View {
        VStack(spacing: 8) {
            Text(glyph.link)
                .font(_00013_icon(28))
                .foregroundStyle(palette.gold)
            Text("LIVE PAIR")
                .font(_00012_mono_bold(24))
                .tracking(4)
                .foregroundStyle(palette.gold)
            Text("photo + video \u{2192} live photo")
                .font(_00011_mono(12))
                .foregroundStyle(palette.muted)
        }
        .frame(maxWidth: .infinity)
        .padding(.top, 8)
    }

    func _00021_pick_button() -> some View {
        Button { picking = true } label: {
            HStack(spacing: 12) {
                if busy {
                    spinner_view()
                } else {
                    Text(glyph.folder).font(_00013_icon(16))
                }
                Text(busy ? "SAVING" : "PICK FILES")
                    .font(_00012_mono_bold(16))
                    .tracking(2)
            }
            .foregroundStyle(palette.bg)
            .frame(maxWidth: .infinity)
            .frame(height: 56)
            .background(busy ? palette.gold_dim : palette.gold)
        }
        .buttonStyle(.plain)
        .disabled(busy)
    }

    func _00022_hint() -> some View {
        HStack(spacing: 12) {
            HStack(spacing: 8) {
                Text(glyph.image).font(_00013_icon(14))
                Text("+").font(_00012_mono_bold(14))
                Text(glyph.film).font(_00013_icon(14))
            }
            .foregroundStyle(palette.gold)
            Text("pick the photo and video of each pair, same name. many pairs at once is fine.")
                .font(_00011_mono(12))
                .foregroundStyle(palette.muted)
                .frame(maxWidth: .infinity, alignment: .leading)
        }
        .padding(16)
        .background(palette.card)
        .overlay(Rectangle().stroke(palette.line, lineWidth: 2))
    }

    func _00023_results() -> some View {
        VStack(spacing: 8) {
            if entries.isEmpty && tab == .pair {
                Text("nothing imported yet")
                    .font(_00011_mono(12))
                    .foregroundStyle(palette.muted)
                    .frame(maxWidth: .infinity)
                    .padding(.vertical, 32)
            }
            ForEach(entries) { entry in
                HStack(alignment: .top, spacing: 12) {
                    Text(entry.ok ? glyph.check : glyph.xmark)
                        .font(_00013_icon(14))
                        .foregroundStyle(entry.ok ? palette.gold : palette.red)
                        .frame(width: 16)
                    VStack(alignment: .leading, spacing: 4) {
                        Text(entry.title)
                            .font(_00012_mono_bold(13))
                            .foregroundStyle(palette.text)
                        Text(entry.detail)
                            .font(_00011_mono(11))
                            .foregroundStyle(palette.muted)
                    }
                    Spacer(minLength: 0)
                }
                .padding(12)
                .background(palette.card)
                .overlay(Rectangle().stroke(entry.ok ? palette.line : palette.red, lineWidth: 2))
            }
        }
    }

    func _00024_footer() -> some View {
        let saved = entries.filter { $0.ok }.count
        let failed = entries.count - saved
        return HStack(spacing: 16) {
            HStack(spacing: 6) {
                Text(glyph.check).font(_00013_icon(12))
                Text("\(saved)").font(_00011_mono(12))
            }
            .foregroundStyle(palette.gold)
            HStack(spacing: 6) {
                Text(glyph.xmark).font(_00013_icon(12))
                Text("\(failed)").font(_00011_mono(12))
            }
            .foregroundStyle(failed > 0 ? palette.red : palette.muted)
        }
        .frame(maxWidth: .infinity)
        .frame(height: 24)
    }

    @MainActor
    func _00001_import(_ urls: [URL]) async {
        busy = true
        defer { busy = false }
        let status = await PHPhotoLibrary.requestAuthorization(for: .addOnly)
        guard status == .authorized || status == .limited else {
            entries.insert(log_entry(ok: false, title: "NO ACCESS", detail: "allow Photos in Settings > Live Pair"), at: 0)
            return
        }
        let files: [URL]
        do {
            files = try _00002_copy_in(urls)
        } catch {
            entries.insert(log_entry(ok: false, title: "READ FAILED", detail: error.localizedDescription), at: 0)
            return
        }
        let pairs = _00003_pair(files)
        if pairs.isEmpty {
            entries.insert(log_entry(ok: false, title: "NO PAIR", detail: "need a .heic/.jpg and a .mov with the same name"), at: 0)
            return
        }
        for pair in pairs {
            let name = pair.still.deletingPathExtension().lastPathComponent
            do {
                try await _00004_save(still: pair.still, movie: pair.movie)
                entries.insert(log_entry(ok: true, title: name, detail: "saved as live photo"), at: 0)
            } catch {
                let ns = error as NSError
                entries.insert(log_entry(ok: false, title: name, detail: "\(ns.domain) \(ns.code): \(ns.localizedDescription)"), at: 0)
            }
        }
    }

    func _00002_copy_in(_ urls: [URL]) throws -> [URL] {
        let dir = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        try FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
        var out: [URL] = []
        for url in urls {
            let scoped = url.startAccessingSecurityScopedResource()
            defer { if scoped { url.stopAccessingSecurityScopedResource() } }
            let dst = dir.appendingPathComponent(url.lastPathComponent)
            try FileManager.default.copyItem(at: url, to: dst)
            out.append(dst)
        }
        return out
    }

    func _00003_pair(_ files: [URL]) -> [(still: URL, movie: URL)] {
        var stills: [String: URL] = [:]
        var movies: [String: URL] = [:]
        for file in files {
            let base = file.deletingPathExtension().lastPathComponent.lowercased()
            let ext = file.pathExtension.lowercased()
            if ["jpg", "jpeg", "heic", "heif"].contains(ext) {
                stills[base] = file
            } else if ["mov", "mp4"].contains(ext) {
                movies[base] = file
            }
        }
        var pairs: [(still: URL, movie: URL)] = []
        for (base, still) in stills.sorted(by: { $0.key < $1.key }) {
            if let movie = movies[base] {
                pairs.append((still: still, movie: movie))
            }
        }
        if pairs.isEmpty, stills.count == 1, movies.count == 1, let still = stills.values.first, let movie = movies.values.first {
            pairs.append((still: still, movie: movie))
        }
        return pairs
    }

    func _00004_save(still: URL, movie: URL) async throws {
        try await PHPhotoLibrary.shared().performChanges {
            let options = PHAssetResourceCreationOptions()
            options.shouldMoveFile = true
            let request = PHAssetCreationRequest.forAsset()
            request.addResource(with: .photo, fileURL: still, options: options)
            request.addResource(with: .pairedVideo, fileURL: movie, options: options)
        }
    }
}
