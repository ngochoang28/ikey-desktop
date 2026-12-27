import Foundation
import ReplayKit
import SwiftUI
import UIKit

struct BroadcastPickerView: UIViewRepresentable {
    func makeUIView(context: Context) -> RPSystemBroadcastPickerView {
        let picker = RPSystemBroadcastPickerView(frame: CGRect(x: 0, y: 0, width: 72, height: 72))
        picker.showsMicrophoneButton = false
        // Dynamically discover the embedded .appex Bundle ID so it works even after Sideloadly re-signs!
        if let plugInsURL = Bundle.main.builtInPlugInsURL,
           let items = try? FileManager.default.contentsOfDirectory(
               at: plugInsURL,
               includingPropertiesForKeys: nil
           ) {
            for url in items where url.pathExtension == "appex" {
                if let extBundleId = Bundle(url: url)?.bundleIdentifier {
                    picker.preferredExtension = extBundleId
                    break
                }
            }
        }
        for subview in picker.subviews {
            if let button = subview as? UIButton {
                button.imageView?.tintColor = .white
            }
        }
        return picker
    }

    func updateUIView(_ uiView: RPSystemBroadcastPickerView, context: Context) {}
}

struct ContentView: View {
    var body: some View {
        ZStack {
            Color(red: 0.05, green: 0.07, blue: 0.10)
                .ignoresSafeArea()

            VStack(spacing: 22) {
                Text("iKeyStream 60 FPS")
                    .font(.system(size: 28, weight: .bold))
                    .foregroundColor(.white)

                Text("Truyền hình H.264 phần cứng qua cáp USB (cổng 9200) cho iKeyDesktop trên Windows.")
                    .font(.system(size: 14))
                    .foregroundColor(Color(white: 0.72))
                    .multilineTextAlignment(.center)
                    .padding(.horizontal, 24)

                ZStack {
                    Circle()
                        .fill(Color(red: 0.12, green: 0.44, blue: 0.92))
                        .frame(width: 96, height: 96)
                        .shadow(color: Color.blue.opacity(0.45), radius: 14)

                    BroadcastPickerView()
                        .frame(width: 72, height: 72)
                }
                .padding(.vertical, 8)

                VStack(alignment: .leading, spacing: 8) {
                    Text("Cách dùng:")
                        .font(.headline)
                        .foregroundColor(Color(red: 0.22, green: 0.74, blue: 0.97))
                    Text("1. Cắm cáp USB nối iPhone với máy Windows.")
                    Text("2. Bấm nút tròn xanh ở trên -> chọn \"Bắt đầu phát sóng\".")
                    Text("3. Mở game (Free Fire) — iKeyDesktop sẽ tự chuyển sang 60 FPS H.264.")
                }
                .font(.system(size: 13))
                .foregroundColor(Color(white: 0.85))
                .padding(16)
                .background(Color(red: 0.09, green: 0.11, blue: 0.15))
                .cornerRadius(12)
                .padding(.horizontal, 20)
            }
        }
    }
}
