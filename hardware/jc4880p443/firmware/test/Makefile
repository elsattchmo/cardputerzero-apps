# Builds p4sim: main/cyd.c (the firmware's cydproto), main/blescan.c (BLE scan results) and main/vnc.c + vncdec.c (the VNC viewer) natively, for cydscreen's tests. make -C hardware/jc4880p443/firmware/test
FW := ..
CFLAGS := -O1 -g -Wall -Wextra -Wno-unused-parameter -std=gnu17 -Ishim -I$(FW)/main -I../../../../apps/cydscreen/firmware/src -DOPENSSL_SUPPRESS_DEPRECATED -DVNC_RETRY_S=3 -DVNC_LISTEN_PORT=0 -DVNC_FIRST_S=2 -DVNC_ASK_S=3 -DVNC_PASS_S=3 -DVNC_GAP_MS=300 -DVNC_COOL_S=2 -DVNC_STATS_S=1
p4sim-grove: CFLAGS += -DCONFIG_P4_GROVE_UART -DCONFIG_P4_JP1_INPUTS
p4sim-cn2: CFLAGS += -DCONFIG_P4_GROVE_UART -DCONFIG_P4_GROVE_CN2 -DCONFIG_P4_JP1_INPUTS
p4sim p4sim-grove p4sim-cn2: p4sim.c $(FW)/main/cyd.c $(FW)/main/blescan.c $(FW)/main/vnc.c $(FW)/main/vncdec.c $(wildcard shim/*.h shim/*/*.h $(FW)/main/*.h ../../../../apps/cydscreen/firmware/src/*.h)
	$(CC) $(CFLAGS) -o $@ p4sim.c $(FW)/main/cyd.c $(FW)/main/blescan.c $(FW)/main/vnc.c $(FW)/main/vncdec.c -lz -lcrypto -lpthread
gpt_test: gpt_test.c $(FW)/main/gpt.c $(FW)/main/gpt.h
	$(CC) -O1 -g -Wall -Wextra -std=gnu17 -I$(FW)/main -o $@ gpt_test.c $(FW)/main/gpt.c
clean:
	rm -f p4sim p4sim-grove p4sim-cn2 gpt_test
