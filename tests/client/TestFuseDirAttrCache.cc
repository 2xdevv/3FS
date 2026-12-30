#include <gtest/gtest.h>

#include "fbs/meta/Schema.h"
#include "fuse/FuseClients.h"

// When the attributes cached for an inode may answer GETATTR (dir_attr_cache_timeout).
namespace hf3fs::test {
namespace {

const auto kStart = SteadyTime{} + 1_h;

meta::Inode inodeOf(auto type) { return meta::Inode(meta::InodeId(100), meta::InodeData{std::move(type)}); }

std::optional<double> timeoutAt(fuse::RcInode &inode, SteadyTime now, double maxAge = 5) {
  return inode.cachedDirAttrTimeout(*inode.inode.load(), maxAge, now);
}

TEST(TestFuseDirAttrCache, KernelGetsOnlyTheRemainingLifetime) {
  fuse::RcInode dir(inodeOf(meta::Directory{}), 1, kStart);
  EXPECT_DOUBLE_EQ(timeoutAt(dir, kStart).value(), 5);
  EXPECT_DOUBLE_EQ(timeoutAt(dir, kStart + 4_s).value(), 1);
  EXPECT_FALSE(timeoutAt(dir, kStart + 5_s));
  EXPECT_FALSE(timeoutAt(dir, kStart + 4_s, 2));
}

TEST(TestFuseDirAttrCache, OnlyPlainDirectories) {
  fuse::RcInode file(inodeOf(meta::File{}), 1, kStart);
  EXPECT_FALSE(timeoutAt(file, kStart));
  meta::Directory blobDir;
  blobDir.blobDir.emplace();
  fuse::RcInode blob(inodeOf(blobDir), 1, kStart);
  EXPECT_FALSE(timeoutAt(blob, kStart));
}

TEST(TestFuseDirAttrCache, LocalChangeRejectsEarlierRequests) {
  fuse::RcInode dir(inodeOf(meta::Directory{}), 1, kStart);
  dir.attrsChanged(kStart + 2_s);
  EXPECT_FALSE(timeoutAt(dir, kStart + 2_s));
  // A GETATTR sent before the change finished may carry the old attributes, even if it is the newest snapshot.
  dir.storeInodeSnapshot(inodeOf(meta::Directory{}), kStart + 1_s);
  EXPECT_FALSE(timeoutAt(dir, kStart + 3_s));
  // An older change that is recorded late does not reopen the window.
  dir.attrsChanged(kStart);
  EXPECT_FALSE(timeoutAt(dir, kStart + 3_s));
  dir.storeInodeSnapshot(inodeOf(meta::Directory{}), kStart + 3_s);
  EXPECT_DOUBLE_EQ(timeoutAt(dir, kStart + 4_s).value(), 4);
}

}  // namespace
}  // namespace hf3fs::test
