class AgyUsageBar < Formula
  desc "Vibrant, dynamic Antigravity CLI (agy) usage status bar"
  homepage "https://github.com/anser-lab/agy-usage-bar"
  url "https://github.com/anser-lab/agy-usage-bar/archive/refs/tags/v0.3.0.tar.gz"
  # Replace with the SHA-256 of the v0.3.0 release tarball once tagged:
  sha256 "REPLACE_WITH_RELEASE_TARBALL_SHA256"
  license "MIT"

  depends_on "python@3.11"

  def install
    bin.install "agy_usage_bar.py" => "agy-usage-bar"
  end

  test do
    assert_match "Antigravity CLI", shell_output("#{bin}/agy-usage-bar --help")
    assert_match "antigravity", shell_output("#{bin}/agy-usage-bar --list-themes")
  end
end
