# Host (macOS) build of the recompiled engine + test driver.
# The Xcode project builds the same sources for iOS / macOS targets.
CC ?= clang
BUILD ?= ../build/engine-host
CFLAGS ?= -O2 -g
ENGINE_CFLAGS = $(CFLAGS) -ffp-contract=off -fno-strict-aliasing -w -Iruntime -Igenerated -Iinclude

GEN_SRC := $(wildcard generated/*/guest_*.c)
RT_SRC := runtime/vm.c runtime/hle.c runtime/vocalizer.c
OBJS := $(patsubst %.c,$(BUILD)/%.o,$(GEN_SRC) $(RT_SRC))

all: $(BUILD)/cvsay $(BUILD)/cvtest

$(BUILD)/%.o: %.c runtime/rt.h runtime/vm.h
	@mkdir -p $(dir $@)
	$(CC) $(ENGINE_CFLAGS) -c $< -o $@

$(BUILD)/libclassicvocalizer.a: $(OBJS)
	rm -f $@ && ar rcs $@ $^

# -force_load: each engine registers itself from a constructor, so its archive member
# must be linked in even though nothing refers to it by name.
$(BUILD)/cvsay: tools/cvsay.c $(BUILD)/libclassicvocalizer.a
	$(CC) $(CFLAGS) -Iinclude $< -Wl,-force_load,$(BUILD)/libclassicvocalizer.a -o $@

clean:
	rm -rf $(BUILD)

$(BUILD)/cvtest: tools/cvtest.c $(BUILD)/libclassicvocalizer.a
	$(CC) $(CFLAGS) -Iinclude $< -Wl,-force_load,$(BUILD)/libclassicvocalizer.a -o $@
