/* USER CODE BEGIN Header */
/**
  ******************************************************************************
  * @file           : main.c
  * @brief          : Main program body
  ******************************************************************************
  * @attention
  *
  * Copyright (c) 2026 STMicroelectronics.
  * All rights reserved.
  *
  * This software is licensed under terms that can be found in the LICENSE file
  * in the root directory of this software component.
  * If no LICENSE file comes with this software, it is provided AS-IS.
  *
  ******************************************************************************
  */
/* USER CODE END Header */
/* Includes ------------------------------------------------------------------*/
#include "main.h"

/* Private includes ----------------------------------------------------------*/
/* USER CODE BEGIN Includes */
#include <stdio.h>
#include <string.h>
#include <inttypes.h>
#include <stddef.h>
/* USER CODE END Includes */

/* Private typedef -----------------------------------------------------------*/
/* USER CODE BEGIN PTD */

/* USER CODE END PTD */

/* Private define ------------------------------------------------------------*/
/* USER CODE BEGIN PD */
/* Stage 3: CH1 RAW plus interrupt-driven PING/PONG. */
/* Set to 1U to return to test-string-only operation. */
#define UART_TEST_ONLY          0U
#define UART_TEST_PERIOD_MS     1000U
#define UART_TEST_TX_TIMEOUT_MS 20U
#define LED_TEST_PERIOD_MS      200U
#define UART_RX_RING_SIZE       256U
#define UART_MAX_PACKET_BYTES   63U
#define UART_PING_TIMEOUT_MS    5000U
#define HX711_CHANNEL_COUNT     3U
#define HX711_READY_TIMEOUT_MS  150U
#define CAL_SAMPLES            5U
#define CAL_SETTLE_MS          2000U
#define CAL_TIMEOUT_MS         15000U
#define CAL_MAX_REFERENCE_MG   5000000U
#define CAL_CHECK_OFFSET_MG    5000U
#define CAL_CHECK_SPREAD_MG    2000U
#define CAL_LEGACY_MAGIC       UINT32_C(0x43483101) /* CH1, format 1 */
#define CAL_SNAPSHOT_MAGIC     UINT32_C(0x43414C02) /* Three profiles, format 2 */
#define CAL_COMMITTED          UINT16_C(0xC41A)
#define FILTER_WINDOW          3U
#define FILTER_STABLE_SPAN_MG  2000
#define FILTER_MAX_WEIGHT_MG   5000000
#define FILTER_MAX_GAP_MS      2500U
#define BASE_MAX_QUANTITY      999U
#define BASE_TOKEN_LEN         16U
#define BASE_MAX_AGE_MS        2000U
#define PAY_EVENT_LEN         (BASE_TOKEN_LEN + 8U)
#define PAY_TX_LEN            14U
#define ALARM_DEMO_MODE       0U
#define ALARM_TIMEOUT_MS      (ALARM_DEMO_MODE ? 10000U : 60000U)
#define ALARM_BLINK_MS        500U
#define WATCHDOG_PRESCALER     6U
#define WATCHDOG_RELOAD        1249U
#define WATCHDOG_UPDATE_MS     100U
#define WATCHDOG_RESET_MASK    (RCC_CSR_LPWRRSTF | RCC_CSR_WWDGRSTF | RCC_CSR_IWDGRSTF | \
                                RCC_CSR_SFTRSTF | RCC_CSR_PORRSTF | RCC_CSR_PINRSTF)
/* USER CODE END PD */

/* Private macro -------------------------------------------------------------*/
/* USER CODE BEGIN PM */

/* USER CODE END PM */

/* Private variables ---------------------------------------------------------*/
UART_HandleTypeDef huart2;

/* USER CODE BEGIN PV */
typedef struct {
    GPIO_TypeDef *dout_port;
    uint16_t dout_pin;
    GPIO_TypeDef *sck_port;
    uint16_t sck_pin;
} Hx711Pins;

static const Hx711Pins hx711_pins[HX711_CHANNEL_COUNT] = {
    {HX711_1_DOUT_GPIO_Port, HX711_1_DOUT_Pin, HX711_1_SCK_GPIO_Port, HX711_1_SCK_Pin},
    {HX711_2_DOUT_GPIO_Port, HX711_2_DOUT_Pin, HX711_2_SCK_GPIO_Port, HX711_2_SCK_Pin},
    {HX711_3_DOUT_GPIO_Port, HX711_3_DOUT_Pin, HX711_3_SCK_GPIO_Port, HX711_3_SCK_Pin},
};
static uint8_t hx711_pending;

typedef enum {
    CAL_IDLE, CAL_ZERO, CAL_ZERO_READY, CAL_SPAN, CAL_READY, CAL_RESTORED, CAL_CHECK
} CalPhase;

typedef struct {
    uint32_t magic;
    uint32_t revision;
    int32_t zero_sum;
    int32_t zero_spread;
    int32_t span_sum;
    uint32_t reference_mg;
    uint32_t crc;
    uint16_t commit;
    uint16_t reserved;
} CalLegacyRecord;

typedef struct {
    uint32_t revision;
    int32_t zero_sum;
    int32_t zero_spread;
    int32_t span_sum;
    uint32_t reference_mg;
} CalProfile;

typedef struct {
    uint32_t magic;
    uint32_t generation;
    CalProfile profiles[HX711_CHANNEL_COUNT];
    uint32_t crc;
    uint16_t commit;
    uint16_t reserved;
} CalSnapshot;

_Static_assert(sizeof(CalLegacyRecord) == 32U && offsetof(CalLegacyRecord, crc) == 24U,
               "Unexpected legacy calibration Flash layout");
_Static_assert(sizeof(CalSnapshot) == 76U && offsetof(CalSnapshot, commit) == 72U,
               "Unexpected calibration snapshot layout");
_Static_assert(FLASH_PAGE_SIZE == 1024U, "Calibration layout requires 1 KiB pages");
extern const uint8_t __cal_flash_start__[];
static int8_t cal_saved_slot = -1;
static CalSnapshot cal_saved;

typedef struct {
    CalPhase phase;
    uint32_t started_ms;
    CalProfile profile;
    uint8_t count;
    int32_t sum;
    int32_t minimum;
    int32_t maximum;
} CalState;

static CalState calibration[HX711_CHANNEL_COUNT];

typedef struct {
    int32_t samples[FILTER_WINDOW];
    uint8_t next;
    uint8_t count;
} WeightWindow;

typedef struct {
    WeightWindow raw;
    WeightWindow medians;
    uint32_t last_ms;
    int32_t stable_mg;
    uint8_t stable;
} WeightFilter;

static WeightFilter weight_filters[HX711_CHANNEL_COUNT];

typedef struct {
    char token[BASE_TOKEN_LEN + 1U];
    uint32_t quantity;
    uint32_t unit_mg;
    int32_t total_mg;
    uint32_t current_quantity;
    uint32_t movement_sequence;
    uint32_t event_sequence;
    uint32_t event_started_ms;
    uint32_t paid;
    uint32_t last_pay_event;
    uint32_t last_pay_quantity;
    char last_tx[PAY_TX_LEN + 1U];
    uint8_t stock_ready;
    uint8_t paid_return;
    uint8_t alarm_latched;
    uint8_t recovery_pending;
} ShelfBaseline;

static ShelfBaseline shelf_baselines[HX711_CHANNEL_COUNT];
static uint8_t incident_storage_fault;
volatile uint32_t watchdog_reset_flags;
volatile uint32_t watchdog_refresh_count;
volatile uint8_t watchdog_test_skip_refresh = 0U;
static uint8_t watchdog_started;

volatile int32_t hx711_ch1_raw = 0;
volatile uint8_t hx711_ch1_ok = 0;
volatile uint32_t uart_test_tx_count = 0;
volatile uint32_t uart_test_tx_error_count = 0;
volatile HAL_StatusTypeDef uart_test_tx_status = HAL_OK;
static uint32_t uart_test_last_ms = 0;
static uint32_t led_test_last_ms = 0;
volatile uint32_t uart_raw_tx_count = 0;
volatile uint32_t uart_raw_tx_error_count = 0;
volatile HAL_StatusTypeDef uart_raw_tx_status = HAL_OK;
static uint8_t uart_rx_byte;
static volatile uint8_t uart_rx_ring[UART_RX_RING_SIZE];
static volatile uint16_t uart_rx_head = 0U;
static volatile uint16_t uart_rx_tail = 0U;
static volatile uint8_t uart_rx_resync_requested = 0U;
static char uart_line[UART_MAX_PACKET_BYTES];
static uint8_t uart_line_length = 0U;
static uint8_t uart_line_discarding = 0U;
static uint32_t uart_last_ping_ms = 0U;
static uint8_t uart_ping_timeout_latched = 0U;
volatile uint8_t uart_pc_link_ok = 0U;
volatile uint32_t uart_ping_count = 0U;
volatile uint32_t uart_ping_timeout_count = 0U;
volatile uint32_t uart_reply_tx_count = 0U;
volatile uint32_t uart_reply_tx_error_count = 0U;
volatile uint32_t uart_unknown_command_count = 0U;
volatile uint32_t uart_invalid_packet_count = 0U;
volatile uint32_t uart_rx_overflow_count = 0U;
volatile uint32_t uart_rx_hardware_error_count = 0U;
volatile uint32_t uart_rx_last_hal_error = 0U;
volatile uint32_t uart_rx_arm_error_count = 0U;
/* USER CODE END PV */

/* Private function prototypes -----------------------------------------------*/
void SystemClock_Config(void);
static void MX_GPIO_Init(void);
static void MX_USART2_UART_Init(void);
/* USER CODE BEGIN PFP */

/* USER CODE END PFP */

/* Private user code ---------------------------------------------------------*/
/* USER CODE BEGIN 0 */
static void Watchdog_CaptureReset(void)
{
    watchdog_reset_flags = RCC->CSR & WATCHDOG_RESET_MASK;
    SET_BIT(RCC->CSR, RCC_CSR_RMVF);
}

static void Watchdog_Start(void)
{
    _Static_assert(WATCHDOG_RELOAD <= IWDG_RLR_RL, "Watchdog reload exceeds 12 bits");
    /* Pause the watchdog only while the debugger has halted the CPU. */
    SET_BIT(DBGMCU->CR, DBGMCU_CR_DBG_IWDG_STOP);
    IWDG->KR = 0xCCCCU;
    IWDG->KR = 0x5555U;
    IWDG->PR = WATCHDOG_PRESCALER;
    IWDG->RLR = WATCHDOG_RELOAD;
    uint32_t started = HAL_GetTick();
    while ((IWDG->SR & (IWDG_SR_PVU | IWDG_SR_RVU)) != 0U)
    {
        if ((uint32_t)(HAL_GetTick() - started) >= WATCHDOG_UPDATE_MS)
        {
            Error_Handler();
            return;
        }
    }
    IWDG->KR = 0xAAAAU;
    watchdog_started = 1U;
}

static void Watchdog_Refresh(void)
{
    /* Called only after a complete main-loop iteration, never from an interrupt. */
    if (watchdog_started && watchdog_test_skip_refresh == 0U)
    {
        IWDG->KR = 0xAAAAU;
        ++watchdog_refresh_count;
    }
}

static const char *Watchdog_ResetCause(void)
{
    if (watchdog_reset_flags & RCC_CSR_IWDGRSTF) return "WATCHDOG";
    if (watchdog_reset_flags & RCC_CSR_WWDGRSTF) return "WINDOW";
    if (watchdog_reset_flags & RCC_CSR_LPWRRSTF) return "LOWPOWER";
    if (watchdog_reset_flags & RCC_CSR_SFTRSTF) return "SOFTWARE";
    if (watchdog_reset_flags & RCC_CSR_PORRSTF) return "POWER";
    if (watchdog_reset_flags & RCC_CSR_PINRSTF) return "PIN";
    return "OTHER";
}

static uint8_t Pay_BasisLocked(const ShelfBaseline *baseline)
{
    return baseline->token[0] != '\0' &&
           (incident_storage_fault || baseline->recovery_pending || baseline->alarm_latched || baseline->paid_return ||
            baseline->quantity - baseline->current_quantity > baseline->paid);
}
/* Only called after this module's DOUT goes low. Read one conversion. */
static uint8_t HX711_ReadReady(const Hx711Pins *pins, int32_t *result)
{
    uint32_t data = 0U;

    uint32_t primask = __get_PRIMASK();
    for (int i = 0; i < 24; i++)
    {
        /* Protect HIGH only; UART interrupts may run while SCK is LOW. */
        __disable_irq();
        HAL_GPIO_WritePin(pins->sck_port, pins->sck_pin, GPIO_PIN_SET);
        for (volatile int d = 0; d < 3; d++) __NOP();
        data <<= 1;
        if (HAL_GPIO_ReadPin(pins->dout_port, pins->dout_pin) == GPIO_PIN_SET)
            data |= 1U;
        HAL_GPIO_WritePin(pins->sck_port, pins->sck_pin, GPIO_PIN_RESET);
        __set_PRIMASK(primask);
        for (volatile int d = 0; d < 3; d++) __NOP();
    }

    /* Pulse 25 selects input A, gain 128 for the next conversion. */
    __disable_irq();
    HAL_GPIO_WritePin(pins->sck_port, pins->sck_pin, GPIO_PIN_SET);
    for (volatile int d = 0; d < 3; d++) __NOP();
    HAL_GPIO_WritePin(pins->sck_port, pins->sck_pin, GPIO_PIN_RESET);
    GPIO_PinState conversion_started = HAL_GPIO_ReadPin(pins->dout_port, pins->dout_pin);
    __set_PRIMASK(primask);
    /* DOUT goes high after pulse 25. A stuck-low pin is a failed read. */
    if (conversion_started != GPIO_PIN_SET)
        return 0U;

    if (data & 0x800000U)
        *result = (int32_t)data - 0x1000000;
    else
        *result = (int32_t)data;
    return 1;
}


/* LF-terminated ASCII; length includes LF and excludes the C terminator. */
static void UART_SendTest(void)
{
    static const uint8_t packet[] = "UART_TEST,STM32F103RB\n";
    _Static_assert(sizeof(packet) - 1U <= 63U, "UART test packet too long");

    uart_test_tx_status = HAL_UART_Transmit(&huart2, (uint8_t *)packet,
                                          (uint16_t)(sizeof(packet) - 1U),
                                          UART_TEST_TX_TIMEOUT_MS);
    if (uart_test_tx_status == HAL_OK)
    {
        uart_test_tx_count++;
    }
    else
    {
        uart_test_tx_error_count++;
    }
}


/* Diagnostic ADC counts, not grams: RAW,channel,raw,read_ok plus LF. */
static void UART_SendRaw(uint8_t channel, int32_t raw, uint8_t ok)
{
    char packet[64];
    int length = snprintf(packet, sizeof(packet), "RAW,%u,%" PRId32 ",%u\n",
                          (unsigned int)channel, ok ? raw : 0, (unsigned int)ok);

    if ((length <= 0) || (length >= (int)sizeof(packet)) || (length > 63))
    {
        uart_raw_tx_status = HAL_ERROR;
        uart_raw_tx_error_count++;
        return;
    }

    uart_raw_tx_status = HAL_UART_Transmit(&huart2, (uint8_t *)packet,
                                         (uint16_t)length,
                                         UART_TEST_TX_TIMEOUT_MS);
    if (uart_raw_tx_status == HAL_OK)
    {
        uart_raw_tx_count++;
    }
    else
    {
        uart_raw_tx_error_count++;
    }
}

/* Stage 3 UART receive helpers: ISR queues bytes; main parses complete lines. */
static void UART_ArmReceive(void)
{
    if (huart2.RxState == HAL_UART_STATE_READY)
    {
        if (HAL_UART_Receive_IT(&huart2, &uart_rx_byte, 1U) != HAL_OK)
        {
            uart_rx_arm_error_count++;
            uart_rx_resync_requested = 1U;
        }
    }
}

static void UART_SendReply(const char *message, uint16_t length)
{
    if (HAL_UART_Transmit(&huart2, (uint8_t *)message, length,
                          UART_TEST_TX_TIMEOUT_MS) == HAL_OK)
    {
        uart_reply_tx_count++;
    }
    else
    {
        uart_reply_tx_error_count++;
    }
}

static void UART_SendFormatted(const char *packet, int length)
{
    if (length > 0 && length <= UART_MAX_PACKET_BYTES)
        UART_SendReply(packet, (uint16_t)length);
}

static void Watchdog_SendStatus(void)
{
    char packet[UART_MAX_PACKET_BYTES + 1U];
    int length = snprintf(packet, sizeof(packet), "SYSTEM,%s,%" PRIu32 ",%08" PRIx32 "\n",
                          Watchdog_ResetCause(), HAL_GetTick(), watchdog_reset_flags);
    UART_SendFormatted(packet, length);
}

static uint8_t Cal_IsCapturing(const CalState *cal)
{
    return cal->phase == CAL_ZERO || cal->phase == CAL_SPAN || cal->phase == CAL_CHECK;
}

static int8_t Cal_CaptureIndex(void)
{
    for (uint8_t index = 0U; index < HX711_CHANNEL_COUNT; ++index)
    {
        if (Cal_IsCapturing(&calibration[index]))
            return (int8_t)index;
    }
    return -1;
}

static uint32_t Cal_Crc(const void *data, size_t length)
{
    const uint8_t *bytes = data;
    uint32_t crc = UINT32_MAX;
    for (size_t i = 0; i < length; ++i)
    {
        crc ^= bytes[i];
        for (unsigned int bit = 0; bit < 8U; ++bit)
            crc = (crc >> 1) ^ ((crc & 1U) ? UINT32_C(0xEDB88320) : 0U);
    }
    return ~crc;
}

static uint8_t Cal_ProfileValid(const CalProfile *profile)
{
    const int32_t minimum_sum = -8388607 * (int32_t)CAL_SAMPLES;
    const int32_t maximum_sum =  8388606 * (int32_t)CAL_SAMPLES;
    return profile->revision != 0U && profile->reference_mg > 0U &&
           profile->reference_mg <= CAL_MAX_REFERENCE_MG &&
           profile->zero_sum >= minimum_sum && profile->zero_sum <= maximum_sum &&
           profile->span_sum >= minimum_sum && profile->span_sum <= maximum_sum &&
           profile->zero_spread >= 0 && profile->zero_spread <= 16777213 &&
           profile->zero_sum != profile->span_sum;
}

static uint8_t Cal_SnapshotValid(const CalSnapshot *snapshot)
{
    if (snapshot->magic != CAL_SNAPSHOT_MAGIC || snapshot->generation == 0U ||
        snapshot->commit != CAL_COMMITTED ||
        snapshot->crc != Cal_Crc(snapshot, offsetof(CalSnapshot, crc)))
        return 0U;
    for (uint8_t index = 0U; index < HX711_CHANNEL_COUNT; ++index)
    {
        const CalProfile *profile = &snapshot->profiles[index];
        if (profile->revision != 0U && !Cal_ProfileValid(profile))
            return 0U;
    }
    return 1U;
}

static uintptr_t Cal_SlotAddress(uint32_t slot)
{
    return (uintptr_t)__cal_flash_start__ + slot * FLASH_PAGE_SIZE;
}

static uint8_t Cal_IsNewer(uint32_t candidate, uint32_t previous)
{
    return candidate != previous &&
           (uint32_t)(candidate - previous) < UINT32_C(0x80000000);
}

static void Cal_LoadLegacy(void)
{
    for (uint32_t slot = 0U; slot < 2U; ++slot)
    {
        CalLegacyRecord legacy;
        memcpy(&legacy, (const void *)Cal_SlotAddress(slot), sizeof(legacy));
        CalProfile profile = {
            .revision = legacy.revision, .zero_sum = legacy.zero_sum,
            .zero_spread = legacy.zero_spread, .span_sum = legacy.span_sum,
            .reference_mg = legacy.reference_mg,
        };
        if (legacy.magic == CAL_LEGACY_MAGIC && legacy.commit == CAL_COMMITTED &&
            legacy.crc == Cal_Crc(&legacy, offsetof(CalLegacyRecord, crc)) &&
            Cal_ProfileValid(&profile) &&
            (cal_saved_slot < 0 || Cal_IsNewer(profile.revision, cal_saved.profiles[0].revision)))
        {
            cal_saved.profiles[0] = profile;
            cal_saved_slot = (int8_t)slot;
        }
    }
}

static void Cal_LoadSaved(void)
{
    CalSnapshot a;
    CalSnapshot b;
    memcpy(&a, (const void *)Cal_SlotAddress(0U), sizeof(a));
    memcpy(&b, (const void *)Cal_SlotAddress(1U), sizeof(b));
    uint8_t a_ok = Cal_SnapshotValid(&a);
    uint8_t b_ok = Cal_SnapshotValid(&b);
    if (a_ok || b_ok)
    {
        uint8_t pick_b = b_ok && (!a_ok || Cal_IsNewer(b.generation, a.generation));
        cal_saved = pick_b ? b : a;
        cal_saved_slot = pick_b ? 1 : 0;
    }
    else
        Cal_LoadLegacy();

    for (uint8_t index = 0U; index < HX711_CHANNEL_COUNT; ++index)
    {
        if (cal_saved.profiles[index].revision != 0U)
        {
            calibration[index].profile = cal_saved.profiles[index];
            calibration[index].phase = CAL_RESTORED;
        }
    }
}

static uint8_t Cal_Save(uint8_t index, const CalProfile *profile)
{
    uint32_t slot = cal_saved_slot == 0 ? 1U : 0U;
    uintptr_t address = Cal_SlotAddress(slot);
    CalSnapshot record = cal_saved;
    record.magic = CAL_SNAPSHOT_MAGIC;
    if (++record.generation == 0U)
        record.generation = 1U;
    record.profiles[index] = *profile;
    record.commit = UINT16_MAX;
    record.reserved = UINT16_MAX;
    record.crc = Cal_Crc(&record, offsetof(CalSnapshot, crc));
    if (HAL_FLASH_Unlock() != HAL_OK)
        return 0U;

    FLASH_EraseInitTypeDef erase = {
        .TypeErase = FLASH_TYPEERASE_PAGES, .PageAddress = address, .NbPages = 1U,
    };
    uint32_t failed_page;
    HAL_StatusTypeDef result = HAL_FLASHEx_Erase(&erase, &failed_page);
    const uint8_t *bytes = (const uint8_t *)&record;
    for (size_t offset = 0; result == HAL_OK && offset < offsetof(CalSnapshot, commit); offset += 2U)
    {
        uint16_t halfword;
        memcpy(&halfword, bytes + offset, sizeof(halfword));
        if (halfword != UINT16_MAX)
            result = HAL_FLASH_Program(FLASH_TYPEPROGRAM_HALFWORD, address + offset, halfword);
    }
    /* The previous slot stays intact. A power loss before commit leaves this slot invalid. */
    if (result == HAL_OK && memcmp((const void *)address, &record, sizeof(record)) == 0)
        result = HAL_FLASH_Program(FLASH_TYPEPROGRAM_HALFWORD,
                                  address + offsetof(CalSnapshot, commit), CAL_COMMITTED);
    else
        result = HAL_ERROR;

    HAL_FLASH_Lock();
    record.commit = CAL_COMMITTED;
    if (result != HAL_OK || memcmp((const void *)address, &record, sizeof(record)) != 0)
        return 0U;
    cal_saved = record;
    cal_saved_slot = (int8_t)slot;
    return 1U;
}

typedef struct {
    uint32_t magic;
    uint32_t generation;
    uint32_t calibration_revision[HX711_CHANNEL_COUNT];
    ShelfBaseline shelves[HX711_CHANNEL_COUNT];
    uint32_t crc;
    uint16_t commit;
    uint16_t reserved;
} IncidentRecord;

#define INCIDENT_MAGIC UINT32_C(0x494E4301)
#define INCIDENT_COMMITTED UINT16_C(0x1AC7)
#define INCIDENT_PAGES 8U
#define INCIDENT_PER_PAGE (FLASH_PAGE_SIZE / sizeof(IncidentRecord))
#define INCIDENT_SLOTS (INCIDENT_PAGES * INCIDENT_PER_PAGE)
_Static_assert(sizeof(IncidentRecord) % 4U == 0U && INCIDENT_PER_PAGE >= 2U,
               "Incident journal record does not fit the reserved pages");
_Static_assert(sizeof(IncidentRecord) == 268U && offsetof(IncidentRecord, commit) == 264U,
               "Change the incident format version when changing its layout");
extern const uint8_t __incident_flash_start__[];
static int32_t incident_saved_slot = -1;
static IncidentRecord incident_saved;

static uintptr_t Incident_Address(uint32_t slot)
{
    return (uintptr_t)__incident_flash_start__ + (slot / INCIDENT_PER_PAGE) * FLASH_PAGE_SIZE +
           (slot % INCIDENT_PER_PAGE) * sizeof(IncidentRecord);
}

static uint8_t Incident_Blank(uintptr_t address, size_t length)
{
    const uint8_t *bytes = (const uint8_t *)address;
    for (size_t i = 0U; i < length; ++i)
        if (bytes[i] != UINT8_MAX)
            return 0U;
    return 1U;
}

static uint8_t Incident_Hex(const char *text, size_t length)
{
    for (size_t i = 0U; i < length; ++i)
        if (!((text[i] >= '0' && text[i] <= '9') || (text[i] >= 'a' && text[i] <= 'f')))
            return 0U;
    return text[length] == '\0';
}

static uint8_t Incident_Valid(const IncidentRecord *record)
{
    if (record->magic != INCIDENT_MAGIC || record->generation == 0U ||
        record->commit != INCIDENT_COMMITTED ||
        record->crc != Cal_Crc(record, offsetof(IncidentRecord, crc)))
        return 0U;
    for (uint8_t i = 0U; i < HX711_CHANNEL_COUNT; ++i)
    {
        const ShelfBaseline *shelf = &record->shelves[i];
        if (shelf->token[0] == '\0')
            continue;
        if (!Incident_Hex(shelf->token, BASE_TOKEN_LEN) || record->calibration_revision[i] == 0U ||
            shelf->quantity > BASE_MAX_QUANTITY || shelf->current_quantity > shelf->quantity ||
            shelf->paid > shelf->quantity || shelf->unit_mg == 0U ||
            (uint64_t)shelf->quantity * shelf->unit_mg > FILTER_MAX_WEIGHT_MG ||
            shelf->unit_mg > CAL_MAX_REFERENCE_MG ||
            shelf->event_sequence > shelf->movement_sequence ||
            (shelf->event_sequence == 0U &&
             (shelf->current_quantity != shelf->quantity || shelf->paid != 0U)) ||
            shelf->total_mg < -5000 || shelf->total_mg > FILTER_MAX_WEIGHT_MG ||
            shelf->paid_return > 1U || shelf->alarm_latched > 1U)
            return 0U;
        if (shelf->paid != 0U)
        {
            if (shelf->last_tx[0] != 'T' || !Incident_Hex(shelf->last_tx + 4U, 10U) ||
                shelf->last_pay_event == 0U || shelf->last_pay_event > shelf->movement_sequence ||
                shelf->last_pay_quantity == 0U || shelf->last_pay_quantity > shelf->paid)
                return 0U;
            uint32_t prior = 0U;
            for (size_t j = 1U; j < 4U; ++j)
            {
                if (shelf->last_tx[j] < '0' || shelf->last_tx[j] > '9')
                    return 0U;
                prior = prior * 10U + (uint32_t)(shelf->last_tx[j] - '0');
            }
            if (prior + shelf->last_pay_quantity != shelf->paid)
                return 0U;
        }
    }
    return 1U;
}

static void Incident_Load(void)
{
    IncidentRecord candidate;
    uint8_t dirty = 0U;
    for (uint32_t slot = 0U; slot < INCIDENT_SLOTS; ++slot)
    {
        memcpy(&candidate, (const void *)Incident_Address(slot), sizeof(candidate));
        dirty |= !Incident_Blank(Incident_Address(slot), sizeof(candidate));
        if (Incident_Valid(&candidate) &&
            (incident_saved_slot < 0 || Cal_IsNewer(candidate.generation, incident_saved.generation)))
        {
            incident_saved = candidate;
            incident_saved_slot = (int32_t)slot;
        }
    }
    if (incident_saved_slot < 0)
    {
        /* An interrupted first commit contains no acknowledged operation. */
        incident_storage_fault = dirty;
        return;
    }
    memcpy(shelf_baselines, incident_saved.shelves, sizeof(shelf_baselines));
    for (uint8_t i = 0U; i < HX711_CHANNEL_COUNT; ++i)
    {
        ShelfBaseline *shelf = &shelf_baselines[i];
        if (shelf->token[0] == '\0')
            continue;
        shelf->recovery_pending = 1U;
        shelf->stock_ready = 0U;
        /* HAL ticks restart at zero. Never grant a new payment deadline after reset. */
        if (shelf->quantity - shelf->current_quantity > shelf->paid)
            shelf->alarm_latched = 1U;
        if (Cal_ProfileValid(&calibration[i].profile) &&
            calibration[i].profile.revision == incident_saved.calibration_revision[i])
            calibration[i].phase = CAL_READY;
        else
            incident_storage_fault = 1U;
    }
}

static uint8_t Incident_Commit(void)
{
    if (incident_storage_fault)
        return 0U;
    IncidentRecord record = {0};
    record.magic = INCIDENT_MAGIC;
    record.generation = incident_saved.generation + 1U;
    if (record.generation == 0U)
        record.generation = 1U;
    for (uint8_t i = 0U; i < HX711_CHANNEL_COUNT; ++i)
    {
        if (shelf_baselines[i].token[0] == '\0')
            continue;
        record.shelves[i] = shelf_baselines[i];
        record.calibration_revision[i] = calibration[i].profile.revision;
        /* Sampling freshness and recovery holds are RAM state, not new journal events. */
        record.shelves[i].stock_ready = 0U;
        record.shelves[i].recovery_pending = 0U;
        record.shelves[i].event_started_ms = 0U;
    }
    if (incident_saved_slot >= 0 &&
        memcmp(record.shelves, incident_saved.shelves, sizeof(record.shelves)) == 0 &&
        memcmp(record.calibration_revision, incident_saved.calibration_revision,
               sizeof(record.calibration_revision)) == 0)
        return 1U;
    record.reserved = UINT16_MAX;
    record.commit = UINT16_MAX;
    record.crc = Cal_Crc(&record, offsetof(IncidentRecord, crc));
    uint32_t slot = incident_saved_slot < 0 ? 0U : ((uint32_t)incident_saved_slot + 1U) % INCIDENT_SLOTS;
    if (slot % INCIDENT_PER_PAGE != 0U && !Incident_Blank(Incident_Address(slot), sizeof(record)))
        slot = ((slot / INCIDENT_PER_PAGE + 1U) % INCIDENT_PAGES) * INCIDENT_PER_PAGE;
    uintptr_t address = Incident_Address(slot);
    HAL_StatusTypeDef result = HAL_FLASH_Unlock();
    if (result == HAL_OK && slot % INCIDENT_PER_PAGE == 0U)
    {
        FLASH_EraseInitTypeDef erase = {
            .TypeErase = FLASH_TYPEERASE_PAGES, .PageAddress = address, .NbPages = 1U,
        };
        uint32_t failed_page;
        result = HAL_FLASHEx_Erase(&erase, &failed_page);
    }
    const uint8_t *bytes = (const uint8_t *)&record;
    for (size_t offset = 0U; result == HAL_OK && offset < offsetof(IncidentRecord, commit); offset += 2U)
    {
        uint16_t halfword;
        memcpy(&halfword, bytes + offset, sizeof(halfword));
        if (halfword != UINT16_MAX)
            result = HAL_FLASH_Program(FLASH_TYPEPROGRAM_HALFWORD, address + offset, halfword);
    }
    if (result == HAL_OK && memcmp((const void *)address, &record, sizeof(record)) == 0)
        result = HAL_FLASH_Program(FLASH_TYPEPROGRAM_HALFWORD,
                                  address + offsetof(IncidentRecord, commit), INCIDENT_COMMITTED);
    else
        result = HAL_ERROR;
    HAL_FLASH_Lock();
    record.commit = INCIDENT_COMMITTED;
    if (result != HAL_OK || memcmp((const void *)address, &record, sizeof(record)) != 0)
    {
        incident_storage_fault = 1U;
        return 0U;
    }
    incident_saved = record;
    incident_saved_slot = (int32_t)slot;
    return 1U;
}

static void Incident_SendStatus(uint8_t index)
{
    const char *status = incident_storage_fault ? "STORAGE" :
                         (shelf_baselines[index].recovery_pending ? "RECOUNT" : "READY");
    char packet[UART_MAX_PACKET_BYTES + 1U];
    int length = snprintf(packet, sizeof(packet), "RECOVERY,%u,%s\n", (unsigned int)index + 1U, status);
    UART_SendFormatted(packet, length);
}

static void Cal_SendStatus(uint8_t index)
{
    const CalState *cal = &calibration[index];
    const CalProfile *profile = &cal->profile;
    unsigned int channel = (unsigned int)index + 1U;
    char packet[UART_MAX_PACKET_BYTES + 1U];
    int length;
    switch (cal->phase)
    {
    case CAL_ZERO:
    case CAL_SPAN:
    case CAL_CHECK:
        length = snprintf(packet, sizeof(packet), "CAL,%u,%s,%u\n", channel,
                          cal->phase == CAL_ZERO ? "ZERO" :
                          cal->phase == CAL_SPAN ? "SPAN" : "CHECK", (unsigned int)cal->count);
        break;
    case CAL_ZERO_READY:
        length = snprintf(packet, sizeof(packet), "CAL,%u,ZERO_READY,%" PRId32 "\n",
                          channel, profile->zero_sum);
        break;
    case CAL_READY:
    case CAL_RESTORED:
        length = snprintf(packet, sizeof(packet),
                          "CAL,%u,%s,%" PRIu32 ",%" PRId32 ",%" PRId32 ",%" PRIu32 "\n",
                          channel, cal->phase == CAL_READY ? "READY" : "RESTORED",
                          profile->revision, profile->zero_sum, profile->span_sum, profile->reference_mg);
        break;
    default:
        length = snprintf(packet, sizeof(packet), "CAL,%u,IDLE\n", channel);
        break;
    }
    UART_SendFormatted(packet, length);
}

static void Cal_SendError(uint8_t index, const char *reason)
{
    char packet[UART_MAX_PACKET_BYTES + 1U];
    int length = snprintf(packet, sizeof(packet), "CAL,%u,ERROR,%s\n",
                          (unsigned int)index + 1U, reason);
    UART_SendFormatted(packet, length);
}

static void Cal_Cancel(CalState *cal)
{
    if (cal->phase == CAL_ZERO)
        cal->phase = CAL_IDLE;
    else if (cal->phase == CAL_SPAN)
        cal->phase = CAL_ZERO_READY;
    else if (cal->phase == CAL_CHECK)
        cal->phase = CAL_RESTORED;
}

static void Cal_Start(uint8_t index, CalPhase phase)
{
    CalState *cal = &calibration[index];
    if (shelf_baselines[index].token[0] != '\0')
    {
        ShelfBaseline previous = shelf_baselines[index];
        memset(&shelf_baselines[index], 0, sizeof(shelf_baselines[index]));
        if (!Incident_Commit())
        {
            shelf_baselines[index] = previous;
            Cal_SendError(index, "STORAGE");
            return;
        }
    }
    memset(&weight_filters[index], 0, sizeof(weight_filters[index]));
    cal->phase = phase;
    cal->started_ms = HAL_GetTick();
    cal->count = 0U;
    cal->sum = 0;
    Cal_SendStatus(index);
}

static uint8_t Cal_ParseReference(const char *digits, uint32_t *reference)
{
    uint32_t value = 0U;
    if (*digits == '\0')
        return 0U;
    while (*digits != '\0')
    {
        if (*digits < '0' || *digits > '9')
            return 0U;
        /* The previous value was at most 5000000, so multiplication fits. */
        value = 10U * value + (uint32_t)(*digits++ - '0');
        if (value > CAL_MAX_REFERENCE_MG)
            return 0U;
    }
    *reference = value;
    return value != 0U;
}

static void Cal_ProcessCommand(const char *line)
{
    if (strlen(line) < 6U || line[4] < '1' ||
        line[4] >= '1' + HX711_CHANNEL_COUNT || line[5] != ',')
    {
        static const char bad[] = "ERR,0,0,BAD_PACKET\n";
        UART_SendReply(bad, (uint16_t)(sizeof(bad) - 1U));
        return;
    }
    uint8_t index = (uint8_t)(line[4] - '1');
    CalState *cal = &calibration[index];
    const char *action = line + 6U;
    uint32_t reference;
    if (strcmp(action, "CANCEL") == 0)
    {
        char packet[UART_MAX_PACKET_BYTES + 1U];
        Cal_Cancel(cal);
        int length = snprintf(packet, sizeof(packet), "CAL,%u,CANCELLED\n",
                              (unsigned int)index + 1U);
        UART_SendFormatted(packet, length);
        Cal_SendStatus(index);
    }
    else if (!uart_pc_link_ok)
        Cal_SendError(index, "LINK");
    else if (incident_storage_fault)
        Cal_SendError(index, "STORAGE");
    else if (Cal_CaptureIndex() >= 0)
        Cal_SendError(index, "BUSY");
    else if (Pay_BasisLocked(&shelf_baselines[index]))
        Cal_SendError(index, "PAY_OPEN");
    else if (strcmp(action, "ZERO") == 0)
        Cal_Start(index, CAL_ZERO);
    else if (strcmp(action, "CHECK") == 0)
    {
        if (cal->phase == CAL_RESTORED)
            Cal_Start(index, CAL_CHECK);
        else
            Cal_SendError(index, "NO_RESTORE");
    }
    else if (strncmp(action, "SPAN,", 5U) == 0 && Cal_ParseReference(action + 5U, &reference))
    {
        if (cal->phase == CAL_ZERO_READY || cal->phase == CAL_READY)
        {
            cal->profile.reference_mg = reference;
            Cal_Start(index, CAL_SPAN);
        }
        else
            Cal_SendError(index, "NEED_ZERO");
    }
    else
        Cal_SendError(index, "BAD_COMMAND");
}

static uint8_t Cal_ValidRaw(int32_t raw)
{
    return raw > -8388608 && raw < 8388607;
}

static void Cal_CheckSavedZero(uint8_t index, int32_t spread)
{
    CalState *cal = &calibration[index];
    const CalProfile *profile = &cal->profile;
    int64_t delta = (int64_t)profile->span_sum - profile->zero_sum;
    if (delta < 0)
        delta = -delta;
    int64_t offset = (int64_t)cal->sum - profile->zero_sum;
    if (offset < 0)
        offset = -offset;
    if ((int64_t)spread * CAL_SAMPLES * profile->reference_mg > delta * CAL_CHECK_SPREAD_MG)
        Cal_SendError(index, "CHECK_UNSTABLE");
    else if (offset * profile->reference_mg > delta * CAL_CHECK_OFFSET_MG)
        Cal_SendError(index, "ZERO_DRIFT");
    else
    {
        cal->phase = CAL_READY;
        return;
    }
    Cal_Cancel(cal);
}

static void Cal_UseSample(uint8_t index, int32_t raw, uint8_t ok, uint32_t now)
{
    CalState *cal = &calibration[index];
    if (!Cal_IsCapturing(cal))
        return;
    uint32_t elapsed = now - cal->started_ms;
    if (!ok || !Cal_ValidRaw(raw) || elapsed >= CAL_TIMEOUT_MS)
    {
        Cal_Cancel(cal);
        Cal_SendError(index, elapsed >= CAL_TIMEOUT_MS ? "TIMEOUT" : "SENSOR");
        return;
    }
    if (elapsed < CAL_SETTLE_MS)
        return;
    if (cal->count == 0U || raw < cal->minimum)
        cal->minimum = raw;
    if (cal->count == 0U || raw > cal->maximum)
        cal->maximum = raw;
    cal->sum += raw;
    if (++cal->count < CAL_SAMPLES)
        return;

    int32_t spread = cal->maximum - cal->minimum;
    if (cal->phase == CAL_CHECK)
    {
        Cal_CheckSavedZero(index, spread);
        return;
    }
    if (cal->phase == CAL_ZERO)
    {
        cal->profile.zero_sum = cal->sum;
        cal->profile.zero_spread = spread;
        cal->phase = CAL_ZERO_READY;
        return;
    }
    int32_t delta = cal->sum - cal->profile.zero_sum;
    int32_t noise = spread > cal->profile.zero_spread ? spread : cal->profile.zero_spread;
    /* Compare means without losing fractional counts. */
    int32_t threshold = noise * 5;
    if (threshold < 32)
        threshold = 32;
    if (delta <= threshold * (int32_t)CAL_SAMPLES && delta >= -threshold * (int32_t)CAL_SAMPLES)
    {
        Cal_Cancel(cal);
        Cal_SendError(index, "UNSTABLE");
        return;
    }
    CalProfile next = cal->profile;
    next.span_sum = cal->sum;
    if (++next.revision == 0U)
        next.revision = 1U;
    if (!Cal_Save(index, &next))
    {
        Cal_Cancel(cal);
        Cal_SendError(index, "FLASH");
        return;
    }
    cal->profile = next;
    cal->phase = CAL_READY;
}

static uint8_t Cal_ComputeWeight(uint8_t index, int32_t raw, uint8_t ok, int32_t *weight_mg)
{
    const CalState *cal = &calibration[index];
    const CalProfile *profile = &cal->profile;
    if (cal->phase != CAL_READY || !ok || !Cal_ValidRaw(raw))
        return 0U;
    int64_t delta = (int64_t)profile->span_sum - profile->zero_sum;
    int64_t numerator = ((int64_t)raw * CAL_SAMPLES - profile->zero_sum) * profile->reference_mg;
    if (delta < 0)
    {
        delta = -delta;
        numerator = -numerator;
    }
    int64_t mg = (numerator + (numerator < 0 ? -delta / 2 : delta / 2)) / delta;
    /* A 64-bit intermediate is required, but the wire value is signed 32-bit. */
    if (mg < INT32_MIN || mg > INT32_MAX)
        return 0U;
    *weight_mg = (int32_t)mg;
    return 1U;
}

static void Filter_Push(WeightWindow *window, int32_t mg)
{
    window->samples[window->next] = mg;
    window->next = (uint8_t)((window->next + 1U) % FILTER_WINDOW);
    if (window->count < FILTER_WINDOW)
        ++window->count;
}

static int32_t Filter_Span(const WeightWindow *window, int32_t *sum, int32_t *median)
{
    int32_t low = window->samples[0];
    int32_t high = low;
    *sum = 0;
    for (uint8_t i = 0; i < FILTER_WINDOW; ++i)
    {
        int32_t sample = window->samples[i];
        if (sample < low)
            low = sample;
        if (sample > high)
            high = sample;
        *sum += sample;
    }
    *median = *sum - low - high;
    return high - low;
}

static const char *Filter_Observe(WeightFilter *filter, int32_t mg, uint32_t now,
                                  int32_t *stable_mg)
{
    if (filter->raw.count != 0U && (uint32_t)(now - filter->last_ms) > FILTER_MAX_GAP_MS)
        memset(filter, 0, sizeof(*filter));
    filter->last_ms = now;
    Filter_Push(&filter->raw, mg);
    if (filter->raw.count < FILTER_WINDOW)
        return "WAIT";

    int32_t sum, median;
    int32_t raw_span = Filter_Span(&filter->raw, &sum, &median);
    Filter_Push(&filter->medians, median);
    /* A median can hide a short shock. The unfiltered window must also be stable. */
    if (raw_span > FILTER_STABLE_SPAN_MG)
        return "MOVING";
    if (filter->medians.count < FILTER_WINDOW)
        return "WAIT";
    if (Filter_Span(&filter->medians, &sum, &median) > FILTER_STABLE_SPAN_MG)
        return "MOVING";
    *stable_mg = sum / (int32_t)FILTER_WINDOW;
    return "STABLE";
}

static void Filter_Send(uint8_t index, const char *invalid_reason, int32_t mg, uint32_t now)
{
    WeightFilter *filter = &weight_filters[index];
    char packet[UART_MAX_PACKET_BYTES + 1U];
    unsigned int channel = (unsigned int)index + 1U;
    int length;
    if (invalid_reason != NULL)
    {
        memset(filter, 0, sizeof(*filter));
        length = snprintf(packet, sizeof(packet), "FILTER,%u,%s,NA\n", channel, invalid_reason);
    }
    else
    {
        int32_t stable_mg = 0;
        const char *status = Filter_Observe(filter, mg, now, &stable_mg);
        filter->stable = strcmp(status, "STABLE") == 0;
        if (filter->stable)
        {
            filter->stable_mg = stable_mg;
            length = snprintf(packet, sizeof(packet), "FILTER,%u,STABLE,%" PRId32 "\n",
                              channel, stable_mg);
        }
        else
            length = snprintf(packet, sizeof(packet), "FILTER,%u,%s,NA\n", channel, status);
    }
    UART_SendFormatted(packet, length);
}

static void Cal_SendWeight(uint8_t index, int32_t raw, uint8_t ok, uint32_t now)
{
    char packet[UART_MAX_PACKET_BYTES + 1U];
    int32_t mg = 0;
    unsigned int channel = (unsigned int)index + 1U;
    int length;
    uint8_t valid = Cal_ComputeWeight(index, raw, ok, &mg);
    if (valid)
        length = snprintf(packet, sizeof(packet), "WEIGHT,%u,%" PRId32 ",%" PRId32 ",%" PRIu32 "\n",
                          channel, raw, mg, calibration[index].profile.revision);
    else
        length = snprintf(packet, sizeof(packet), "WEIGHT,%u,NA\n", channel);
    UART_SendFormatted(packet, length);
    const char *reason = NULL;
    if (!ok || !Cal_ValidRaw(raw))
        reason = "SENSOR";
    else if (calibration[index].phase != CAL_READY)
        reason = "UNCAL";
    else if (!valid || mg < -FILTER_MAX_WEIGHT_MG || mg > FILTER_MAX_WEIGHT_MG)
        reason = "RANGE";
    Filter_Send(index, reason, mg, now);
}

static void Base_Send(uint8_t index)
{
    const ShelfBaseline *baseline = &shelf_baselines[index];
    char packet[UART_MAX_PACKET_BYTES + 1U];
    unsigned int channel = (unsigned int)index + 1U;
    int length;
    if (baseline->token[0] == '\0')
        length = snprintf(packet, sizeof(packet), "BASE,%u,NONE\n", channel);
    else
        length = snprintf(packet, sizeof(packet), "BASE,%u,ACTIVE,%s,%" PRIu32 ",%" PRIu32 ",%" PRId32 "\n",
                          channel, baseline->token, baseline->quantity, baseline->unit_mg, baseline->total_mg);
    UART_SendFormatted(packet, length);
}

static void Base_Error(uint8_t index, const char *token, const char *reason)
{
    char packet[UART_MAX_PACKET_BYTES + 1U];
    int length = snprintf(packet, sizeof(packet), "BASE,%u,ERR,%.*s,%s\n",
                          (unsigned int)index + 1U, (int)BASE_TOKEN_LEN, token, reason);
    UART_SendFormatted(packet, length);
}

static void Base_BadPacket(void)
{
    static const char error[] = "ERR,0,0,BAD_PACKET\n";
    UART_SendReply(error, (uint16_t)(sizeof(error) - 1U));
}

static uint8_t Base_ParseUnsigned(const char **cursor, uint32_t limit, uint32_t *value)
{
    const char *p = *cursor;
    uint32_t result = 0U;
    while (*p >= '0' && *p <= '9')
    {
        uint32_t digit = (uint32_t)(*p++ - '0');
        if (digit > limit || result > (limit - digit) / 10U)
            return 0U;
        result = result * 10U + digit;
    }
    if (p == *cursor)
        return 0U;
    *cursor = p;
    *value = result;
    return 1U;
}

static void Base_Apply(uint8_t index, const char *token, uint32_t quantity, uint32_t unit_mg);

static void Base_ProcessCommand(const char *line)
{
    if (strlen(line) < 11U + BASE_TOKEN_LEN + 1U || line[5] < '1' ||
        line[5] >= '1' + HX711_CHANNEL_COUNT || line[6] != ',' ||
        strncmp(line + 7U, "SET,", 4U) != 0)
    {
        Base_BadPacket();
        return;
    }
    uint8_t index = (uint8_t)(line[5] - '1');
    const char *token = line + 11U;
    for (uint8_t i = 0; i < BASE_TOKEN_LEN; ++i)
    {
        char digit = token[i];
        if (!((digit >= '0' && digit <= '9') || (digit >= 'a' && digit <= 'f')))
        {
            Base_BadPacket();
            return;
        }
    }
    const char *cursor = token + BASE_TOKEN_LEN;
    uint32_t quantity, unit_mg;
    if (*cursor++ != ',' || !Base_ParseUnsigned(&cursor, BASE_MAX_QUANTITY, &quantity) ||
        *cursor++ != ',' || !Base_ParseUnsigned(&cursor, FILTER_MAX_WEIGHT_MG, &unit_mg) ||
        *cursor != '\0' || unit_mg == 0U)
    {
        Base_Error(index, token, "FORMAT");
        return;
    }
    if (!uart_pc_link_ok)
    {
        Base_Error(index, token, "LINK");
        return;
    }

    ShelfBaseline *baseline = &shelf_baselines[index];
    if (strncmp(baseline->token, token, BASE_TOKEN_LEN) == 0)
    {
        if (baseline->quantity == quantity && baseline->unit_mg == unit_mg)
            Base_Send(index);
        else
            Base_Error(index, token, "TOKEN");
        return;
    }
    if (Pay_BasisLocked(baseline))
    {
        Base_Error(index, token, "PAY_OPEN");
        return;
    }
    Base_Apply(index, token, quantity, unit_mg);
}

static void Base_Apply(uint8_t index, const char *token, uint32_t quantity, uint32_t unit_mg)
{
    ShelfBaseline *baseline = &shelf_baselines[index];
    const WeightFilter *filter = &weight_filters[index];
    if (incident_storage_fault)
    {
        Base_Error(index, token, "STORAGE");
        return;
    }
    if (calibration[index].phase != CAL_READY || !filter->stable ||
        (uint32_t)(HAL_GetTick() - filter->last_ms) >= BASE_MAX_AGE_MS)
    {
        Base_Error(index, token, "NO_STABLE");
        return;
    }
    uint64_t expected = (uint64_t)quantity * unit_mg;
    if (expected > FILTER_MAX_WEIGHT_MG)
    {
        Base_Error(index, token, "RANGE");
        return;
    }
    uint32_t tolerance = (uint32_t)expected / 10U;
    if (tolerance < 5000U)
        tolerance = 5000U;
    /* A neighboring quantity should never satisfy the same expected-weight band. */
    if (tolerance > (unit_mg - 1U) / 2U)
        tolerance = (unit_mg - 1U) / 2U;
    int32_t difference = filter->stable_mg - (int32_t)expected;
    if (difference > (int32_t)tolerance || difference < -(int32_t)tolerance)
    {
        Base_Error(index, token, "COUNT");
        return;
    }
    ShelfBaseline previous = *baseline;
    *baseline = (ShelfBaseline){0};
    memcpy(baseline->token, token, BASE_TOKEN_LEN);
    baseline->token[BASE_TOKEN_LEN] = '\0';
    baseline->quantity = quantity;
    baseline->unit_mg = unit_mg;
    baseline->total_mg = filter->stable_mg;
    baseline->current_quantity = quantity;
    baseline->stock_ready = 1U;
    if (!Incident_Commit())
    {
        *baseline = previous;
        Base_Error(index, token, "STORAGE");
        return;
    }
    Base_Send(index);
}

static void Pay_EventId(const ShelfBaseline *baseline, uint32_t sequence, char *id)
{
    snprintf(id, PAY_EVENT_LEN + 1U, "%s%08" PRIx32, baseline->token, sequence);
}

static void Alarm_Advance(uint8_t index, uint32_t now)
{
    ShelfBaseline *baseline = &shelf_baselines[index];
    uint32_t removed = baseline->quantity - baseline->current_quantity;
    if (baseline->token[0] == '\0' || baseline->alarm_latched || baseline->paid_return ||
        !baseline->stock_ready || removed <= baseline->paid || baseline->event_sequence == 0U ||
        (uint32_t)(now - weight_filters[index].last_ms) >= BASE_MAX_AGE_MS ||
        (uint32_t)(now - baseline->event_started_ms) < ALARM_TIMEOUT_MS)
        return;

    baseline->alarm_latched = 1U;
    (void)Incident_Commit();
    char event_id[PAY_EVENT_LEN + 1U];
    char packet[UART_MAX_PACKET_BYTES + 1U];
    Pay_EventId(baseline, baseline->event_sequence, event_id);
    int length = snprintf(packet, sizeof(packet), "ALARM,%s,%u,%" PRIu32 "\n",
                          event_id, (unsigned int)index + 1U, removed - baseline->paid);
    UART_SendFormatted(packet, length);
}

static void Alarm_UpdateOutputs(uint32_t now)
{
    uint8_t active = incident_storage_fault, pending = 0U, review = incident_storage_fault, alarm = 0U;
    for (uint8_t index = 0U; index < HX711_CHANNEL_COUNT; ++index)
    {
        const ShelfBaseline *baseline = &shelf_baselines[index];
        if (baseline->token[0] == '\0')
            continue;
        active = 1U;
        alarm |= baseline->alarm_latched;
        review |= baseline->recovery_pending || baseline->paid_return || !baseline->stock_ready ||
                  (uint32_t)(now - weight_filters[index].last_ms) >= BASE_MAX_AGE_MS;
        pending |= baseline->quantity - baseline->current_quantity > baseline->paid;
    }

    uint8_t blink = (uint8_t)((now / ALARM_BLINK_MS) & 1U);
    HAL_GPIO_WritePin(LED_GREEN_GPIO_Port, LED_GREEN_Pin,
                      (active && !alarm && !review && !pending) ? GPIO_PIN_SET : GPIO_PIN_RESET);
    HAL_GPIO_WritePin(LED_YELLOW_GPIO_Port, LED_YELLOW_Pin,
                      (!alarm && (review || pending) && blink) ? GPIO_PIN_SET : GPIO_PIN_RESET);
    HAL_GPIO_WritePin(LED_RED_GPIO_Port, LED_RED_Pin,
                      (alarm || (review && !blink)) ? GPIO_PIN_SET : GPIO_PIN_RESET);
    /* SZH-SDBJ-006 sounds when its input is LOW. */
    HAL_GPIO_WritePin(BUZZER_GPIO_Port, BUZZER_Pin, alarm ? GPIO_PIN_RESET : GPIO_PIN_SET);
}

static void Pay_SendState(uint8_t index)
{
    const ShelfBaseline *baseline = &shelf_baselines[index];
    char event_id[PAY_EVENT_LEN + 1U] = "0";
    if (baseline->event_sequence != 0U)
        Pay_EventId(baseline, baseline->event_sequence, event_id);
    uint32_t removed = baseline->quantity - baseline->current_quantity;
    const char *state = "NORMAL";
    uint32_t remaining = 0U;
    if (baseline->alarm_latched)
        state = "ALARM";
    else if (incident_storage_fault || baseline->recovery_pending || baseline->paid_return || !baseline->stock_ready)
        state = "REVIEW";
    else if (removed > baseline->paid)
    {
        state = "PENDING";
        uint32_t elapsed = (uint32_t)(HAL_GetTick() - baseline->event_started_ms);
        if (elapsed < ALARM_TIMEOUT_MS)
            remaining = ALARM_TIMEOUT_MS - elapsed;
    }
    char packet[UART_MAX_PACKET_BYTES + 1U];
    int length = snprintf(packet, sizeof(packet), "STATE,%s,%u,%s,%" PRIu32 ",%" PRIu32 ",%" PRIu32 "\n",
                          event_id, (unsigned int)index + 1U, state, removed, baseline->paid, remaining);
    UART_SendFormatted(packet, length);
}

static uint8_t Pay_IsHex(const char *value, size_t length)
{
    for (size_t i = 0U; i < length; ++i)
    {
        char digit = value[i];
        if (!((digit >= '0' && digit <= '9') || (digit >= 'a' && digit <= 'f')))
            return 0U;
    }
    return 1U;
}

static void Alarm_Clear(const char *line)
{
    const size_t prefix = 8U;
    if (strlen(line) < prefix + PAY_EVENT_LEN + 1U + BASE_TOKEN_LEN + 2U ||
        line[6] < '1' || line[6] >= '1' + HX711_CHANNEL_COUNT || line[7] != ',')
    {
        Base_BadPacket();
        return;
    }
    const char *event_id = line + prefix;
    const char *token = event_id + PAY_EVENT_LEN + 1U;
    const char *count = token + BASE_TOKEN_LEN + 1U;
    uint32_t quantity;
    if (!Pay_IsHex(event_id, PAY_EVENT_LEN) || event_id[PAY_EVENT_LEN] != ',' ||
        !Pay_IsHex(token, BASE_TOKEN_LEN) || token[BASE_TOKEN_LEN] != ',' ||
        !Base_ParseUnsigned(&count, BASE_MAX_QUANTITY, &quantity) || *count != '\0')
    {
        Base_BadPacket();
        return;
    }
    uint8_t index = (uint8_t)(line[6] - '1');
    const ShelfBaseline *baseline = &shelf_baselines[index];
    char current_id[PAY_EVENT_LEN + 1U];
    Pay_EventId(baseline, baseline->event_sequence, current_id);
    if (!uart_pc_link_ok || (uint32_t)(HAL_GetTick() - uart_last_ping_ms) >= UART_PING_TIMEOUT_MS)
        Base_Error(index, token, "LINK");
    else if (strncmp(baseline->token, token, BASE_TOKEN_LEN) == 0 && baseline->quantity == quantity)
        Base_Send(index);
    else if ((!baseline->alarm_latched && !baseline->paid_return) ||
             strncmp(current_id, event_id, PAY_EVENT_LEN) != 0)
        Base_Error(index, token, "NO_ALARM");
    else
        /* A counted restock can exceed the old baseline. Verify against fresh absolute weight. */
        Base_Apply(index, token, quantity, baseline->unit_mg);
}

static void Stock_Restock(const char *line)
{
    const size_t prefix = sizeof("RESTOCK,") - 1U;
    if (strlen(line) < prefix + 2U + BASE_TOKEN_LEN * 2U + 3U ||
        line[prefix] < '1' || line[prefix] >= '1' + HX711_CHANNEL_COUNT || line[prefix + 1U] != ',')
    {
        Base_BadPacket();
        return;
    }
    uint8_t index = (uint8_t)(line[prefix] - '1');
    const char *previous = line + prefix + 2U;
    const char *token = previous + BASE_TOKEN_LEN + 1U;
    const char *cursor = token + BASE_TOKEN_LEN;
    uint32_t quantity;
    if (!Pay_IsHex(previous, BASE_TOKEN_LEN) || previous[BASE_TOKEN_LEN] != ',' ||
        !Pay_IsHex(token, BASE_TOKEN_LEN) || *cursor++ != ',' ||
        !Base_ParseUnsigned(&cursor, BASE_MAX_QUANTITY, &quantity) || *cursor != '\0')
    {
        Base_BadPacket();
        return;
    }
    const ShelfBaseline *baseline = &shelf_baselines[index];
    if (!uart_pc_link_ok || (uint32_t)(HAL_GetTick() - uart_last_ping_ms) >= UART_PING_TIMEOUT_MS)
        Base_Error(index, token, "LINK");
    else if (strncmp(baseline->token, token, BASE_TOKEN_LEN) == 0)
    {
        if (baseline->quantity == quantity)
            Base_Send(index);
        else
            Base_Error(index, token, "TOKEN");
    }
    else if (strncmp(baseline->token, previous, BASE_TOKEN_LEN) != 0)
        Base_Error(index, token, "BASIS");
    else if (baseline->alarm_latched || baseline->quantity - baseline->current_quantity > baseline->paid)
        Base_Error(index, token, "PAY_OPEN");
    else
        Base_Apply(index, token, quantity, baseline->unit_mg);
}

static void Pay_ProcessCommand(const char *line, uint8_t check_only)
{
    size_t prefix = check_only ? sizeof("PAY_CHECK,") - 1U : sizeof("PAY,") - 1U;
    if (strlen(line) < prefix + PAY_EVENT_LEN + 7U + PAY_TX_LEN)
    {
        Base_BadPacket();
        return;
    }
    const char *event_id = line + prefix;
    const char *fields = event_id + PAY_EVENT_LEN;
    if (!Pay_IsHex(event_id, PAY_EVENT_LEN) || fields[0] != ',' ||
        fields[1] < '1' || fields[1] >= '1' + HX711_CHANNEL_COUNT ||
        fields[2] != ',' || fields[4] != ',')
    {
        Base_BadPacket();
        return;
    }
    uint8_t index = (uint8_t)(fields[1] - '1');
    const char *tx = fields + 5U;
    uint32_t quantity;
    if (!Base_ParseUnsigned(&tx, BASE_MAX_QUANTITY, &quantity) || quantity == 0U ||
        *tx++ != ',' || strlen(tx) != PAY_TX_LEN || tx[0] != 'T' || !Pay_IsHex(tx + 4U, 10U))
    {
        Base_BadPacket();
        return;
    }
    uint32_t prior = 0U;
    for (size_t i = 1U; i < 4U; ++i)
    {
        if (tx[i] < '0' || tx[i] > '9')
        {
            Base_BadPacket();
            return;
        }
        prior = prior * 10U + (uint32_t)(tx[i] - '0');
    }

    ShelfBaseline *baseline = &shelf_baselines[index];
    uint32_t removed = baseline->quantity - baseline->current_quantity;
    char current_id[PAY_EVENT_LEN + 1U];
    const char *error = NULL;
    if (fields[3] != 'A' + index)
        error = "SKU";
    else if (strncmp(baseline->token, event_id, BASE_TOKEN_LEN) != 0)
        error = "BASIS";
    else if (strcmp(baseline->last_tx, tx) == 0)
    {
        Pay_EventId(baseline, baseline->last_pay_event, current_id);
        if (strncmp(current_id, event_id, PAY_EVENT_LEN) != 0 || baseline->last_pay_quantity != quantity)
            error = "TXID";
    }
    else if (check_only)
    {
        /* The paid counter cannot decrease during the life of this baseline. */
        error = !incident_storage_fault && prior == baseline->paid ? "NOT_APPLIED" : "UNKNOWN";
    }
    else
    {
        Alarm_Advance(index, HAL_GetTick());
        Pay_EventId(baseline, baseline->event_sequence, current_id);
        if (incident_storage_fault)
            error = "STORAGE";
        else if (prior != baseline->paid)
            error = "STALE";
        else if (strncmp(current_id, event_id, PAY_EVENT_LEN) != 0)
            error = "CLOSED";
        else if (baseline->alarm_latched)
            error = "ALARM";
        else if (!uart_pc_link_ok || (uint32_t)(HAL_GetTick() - uart_last_ping_ms) >= UART_PING_TIMEOUT_MS)
            error = "LINK";
        else if (baseline->recovery_pending || !baseline->stock_ready || baseline->paid_return ||
                 (uint32_t)(HAL_GetTick() - weight_filters[index].last_ms) >= BASE_MAX_AGE_MS)
            error = "WAIT";
        else if (removed <= baseline->paid || quantity > removed - baseline->paid)
            error = "QTY";
        else
        {
            ShelfBaseline previous = *baseline;
            baseline->paid += quantity;
            baseline->last_pay_event = baseline->event_sequence;
            baseline->last_pay_quantity = quantity;
            memcpy(baseline->last_tx, tx, PAY_TX_LEN + 1U);
            if (!Incident_Commit())
            {
                *baseline = previous;
                error = "STORAGE";
            }
        }
    }
    char packet[UART_MAX_PACKET_BYTES + 1U];
    int length;
    if (error != NULL)
        length = snprintf(packet, sizeof(packet), "%s,%.*s,%s,%s\n",
                          check_only ? "TX_STATUS" : "PAY_ERR", (int)PAY_EVENT_LEN, event_id, tx, error);
    else
        length = snprintf(packet, sizeof(packet), "ACK,%.*s,%s,%" PRIu32 "\n",
                          (int)PAY_EVENT_LEN, event_id, tx, baseline->paid);
    UART_SendFormatted(packet, length);
    if (error == NULL && !check_only)
        Pay_SendState(index);
}

static void Stock_Update(uint8_t index)
{
    ShelfBaseline *baseline = &shelf_baselines[index];
    if (baseline->token[0] == '\0')
        return;

    const WeightFilter *filter = &weight_filters[index];
    const char *status = "WAIT";
    unsigned int channel = (unsigned int)index + 1U;
    char packet[UART_MAX_PACKET_BYTES + 1U];
    baseline->stock_ready = 0U;

    if (incident_storage_fault || baseline->recovery_pending)
        status = "REVIEW";
    else if (filter->stable)
    {
        int32_t unit = (int32_t)baseline->unit_mg;
        int32_t difference = filter->stable_mg - baseline->total_mg;
        int32_t magnitude = difference < 0 ? -difference : difference;
        int32_t items = (magnitude + unit / 2) / unit;
        int32_t residual = magnitude - items * unit;
        int32_t tolerance = unit / 5;
        if (tolerance < 5000)
            tolerance = 5000;
        if (tolerance > (unit - 1) / 2)
            tolerance = (unit - 1) / 2;

        int32_t quantity = (int32_t)baseline->quantity + (difference < 0 ? -items : items);
        status = "REVIEW";
        if (quantity >= 0 && quantity <= (int32_t)baseline->quantity &&
            residual >= -tolerance && residual <= tolerance)
        {
            int32_t movement = quantity - (int32_t)baseline->current_quantity;
            if (movement == 0)
            {
                baseline->stock_ready = 1U;
                status = "OK";
            }
            else if (baseline->movement_sequence < UINT32_MAX)
            {
                ShelfBaseline previous = *baseline;
                uint32_t previous_removed = baseline->quantity - baseline->current_quantity;
                baseline->current_quantity = (uint32_t)quantity;
                ++baseline->movement_sequence;
                uint32_t removed = baseline->quantity - baseline->current_quantity;
                if (removed < baseline->paid)
                    baseline->paid_return = 1U;
                else if (!baseline->alarm_latched && !baseline->paid_return &&
                         previous_removed == baseline->paid && removed > baseline->paid)
                {
                    baseline->event_sequence = baseline->movement_sequence;
                    baseline->event_started_ms = HAL_GetTick();
                }
                baseline->stock_ready = 1U;
                status = "OK";
                const char *direction = movement < 0 ? "REMOVE" : "RETURN";
                uint32_t count = (uint32_t)(movement < 0 ? -movement : movement);
                int length = snprintf(packet, sizeof(packet),
                                      "STOCK_EVT,%u,%s,%" PRIu32 ",%s,%" PRIu32 ",%" PRIu32 "\n",
                                      channel, baseline->token, baseline->movement_sequence, direction,
                                      count, baseline->current_quantity);
                if (Incident_Commit())
                    UART_SendFormatted(packet, length);
                else
                {
                    *baseline = previous;
                    baseline->stock_ready = 0U;
                    status = "REVIEW";
                }
            }
        }
    }

    int length = snprintf(packet, sizeof(packet), "STOCK,%u,%s,%" PRIu32 ",%s,%" PRIu32 "\n",
                          channel, baseline->token, baseline->current_quantity, status, baseline->movement_sequence);
    UART_SendFormatted(packet, length);
    Alarm_Advance(index, HAL_GetTick());
    Pay_SendState(index);
}

static void HX711_Service(uint32_t now)
{
    for (uint8_t index = 0U; index < HX711_CHANNEL_COUNT; ++index)
    {
        uint8_t bit = (uint8_t)(1U << index);
        if ((hx711_pending & bit) == 0U)
            continue;

        const Hx711Pins *pins = &hx711_pins[index];
        int32_t raw = 0;
        uint8_t ok = 0U;
        if ((uint32_t)(now - uart_test_last_ms) < HX711_READY_TIMEOUT_MS)
        {
            if (HAL_GPIO_ReadPin(pins->dout_port, pins->dout_pin) != GPIO_PIN_RESET)
                continue;
            ok = HX711_ReadReady(pins, &raw);
        }
        hx711_pending &= (uint8_t)~bit;
        UART_SendRaw((uint8_t)(index + 1U), raw, ok);

        if (index == 0U)
        {
            hx711_ch1_ok = ok;
            if (ok)
                hx711_ch1_raw = raw;
        }
        uint32_t sampled_at = HAL_GetTick();
        Cal_UseSample(index, raw, ok, sampled_at);
        Cal_SendStatus(index);
        Cal_SendWeight(index, raw, ok, sampled_at);
        Base_Send(index);
        Stock_Update(index);
        Incident_SendStatus(index);
    }
}

static void UART_ProcessByte(uint8_t byte)
{
    if (byte == '\n')
    {
        if (uart_line_discarding != 0U)
        {
            static const char bad[] = "ERR,0,0,BAD_PACKET\n";
            UART_SendReply(bad, (uint16_t)(sizeof(bad) - 1U));
        }
        else if ((uart_line_length == 4U) &&
                 (memcmp(uart_line, "PING", 4U) == 0))
        {
            static const char pong[] = "PONG\n";
            uart_ping_count++;
            uart_last_ping_ms = HAL_GetTick();
            uart_pc_link_ok = 1U;
            uart_ping_timeout_latched = 0U;
            UART_SendReply(pong, (uint16_t)(sizeof(pong) - 1U));
        }
        else if (uart_line_length >= 4U && memcmp(uart_line, "CAL,", 4U) == 0)
        {
            uart_line[uart_line_length] = '\0';
            Cal_ProcessCommand(uart_line);
        }
        else if (uart_line_length >= 5U && memcmp(uart_line, "BASE,", 5U) == 0)
        {
            uart_line[uart_line_length] = '\0';
            Base_ProcessCommand(uart_line);
        }
        else if (uart_line_length >= 4U && memcmp(uart_line, "PAY,", 4U) == 0)
        {
            uart_line[uart_line_length] = '\0';
            Pay_ProcessCommand(uart_line, 0U);
        }
        else if (uart_line_length >= sizeof("PAY_CHECK,") - 1U &&
                 memcmp(uart_line, "PAY_CHECK,", sizeof("PAY_CHECK,") - 1U) == 0)
        {
            uart_line[uart_line_length] = '\0';
            Pay_ProcessCommand(uart_line, 1U);
        }
        else if (uart_line_length >= 6U && memcmp(uart_line, "CLEAR,", 6U) == 0)
        {
            uart_line[uart_line_length] = '\0';
            Alarm_Clear(uart_line);
        }
        else if (uart_line_length >= sizeof("RESTOCK,") - 1U &&
                 memcmp(uart_line, "RESTOCK,", sizeof("RESTOCK,") - 1U) == 0)
        {
            uart_line[uart_line_length] = '\0';
            Stock_Restock(uart_line);
        }
        else if (uart_line_length != 0U)
        {
            static const char unknown[] = "ERR,0,0,UNKNOWN_CMD\n";
            uart_unknown_command_count++;
            UART_SendReply(unknown, (uint16_t)(sizeof(unknown) - 1U));
        }
        uart_line_length = 0U;
        uart_line_discarding = 0U;
        return;
    }

    if (uart_line_discarding != 0U)
    {
        return;
    }
    if ((byte < 32U) || (byte > 126U) ||
        (uart_line_length >= (UART_MAX_PACKET_BYTES - 1U)))
    {
        uart_invalid_packet_count++;
        uart_line_length = 0U;
        uart_line_discarding = 1U;
        return;
    }
    uart_line[uart_line_length++] = (char)byte;
}

static void UART_ProcessReceive(void)
{
    if (uart_rx_resync_requested != 0U)
    {
        uint32_t primask = __get_PRIMASK();
        __disable_irq();
        uart_rx_tail = uart_rx_head;
        uart_rx_resync_requested = 0U;
        __set_PRIMASK(primask);
        uart_line_length = 0U;
        /* Do not accept a suffix of the damaged packet as a command. */
        uart_line_discarding = 1U;
    }

    /* Bound work per main-loop iteration even under continuous input. */
    for (uint16_t processed = 0U; processed < UART_RX_RING_SIZE; processed++)
    {
        if ((uart_rx_tail == uart_rx_head) || (uart_rx_resync_requested != 0U))
        {
            break;
        }
        uint8_t byte = uart_rx_ring[uart_rx_tail];
        uart_rx_tail = (uint16_t)((uart_rx_tail + 1U) % UART_RX_RING_SIZE);
        if (uart_rx_resync_requested != 0U)
        {
            break;
        }
        UART_ProcessByte(byte);
    }
    /* A failed receive re-arm is retried only when HAL reports READY. */
    UART_ArmReceive();
}

static void UART_CheckPingTimeout(void)
{
    if ((uint32_t)(HAL_GetTick() - uart_last_ping_ms) >= UART_PING_TIMEOUT_MS)
    {
        uart_pc_link_ok = 0U;
        if (uart_ping_timeout_latched == 0U)
        {
            uart_ping_timeout_count++;
            uart_ping_timeout_latched = 1U;
        }
    }
}

/* USER CODE END 0 */

/**
  * @brief  The application entry point.
  * @retval int
  */
int main(void)
{

  /* USER CODE BEGIN 1 */
  Watchdog_CaptureReset();

  /* USER CODE END 1 */

  /* MCU Configuration--------------------------------------------------------*/

  /* Reset of all peripherals, Initializes the Flash interface and the Systick. */
  HAL_Init();

  /* USER CODE BEGIN Init */
  Watchdog_Start();

  /* USER CODE END Init */

  /* Configure the system clock */
  SystemClock_Config();

  /* USER CODE BEGIN SysInit */

  /* USER CODE END SysInit */

  /* Initialize all configured peripherals */
  MX_GPIO_Init();
  MX_USART2_UART_Init();
  /* USER CODE BEGIN 2 */
uart_test_last_ms = HAL_GetTick();
  led_test_last_ms = uart_test_last_ms;
  uart_last_ping_ms = uart_test_last_ms;
  Cal_LoadSaved();
  Incident_Load();
  Alarm_UpdateOutputs(HAL_GetTick());
  UART_ArmReceive();
/* USER CODE END 2 */

  /* Infinite loop */
  /* USER CODE BEGIN WHILE */
  while (1)
  {
    /* USER CODE END WHILE */

    /* USER CODE BEGIN 3 */
    UART_ProcessReceive();
    UART_CheckPingTimeout();
    if (!uart_pc_link_ok)
    {
        int8_t active = Cal_CaptureIndex();
        if (active >= 0)
        {
            Cal_Cancel(&calibration[active]);
            Cal_SendError((uint8_t)active, "LINK");
        }
    }
    uint32_t now = HAL_GetTick();

    if ((uint32_t)(now - uart_test_last_ms) >= UART_TEST_PERIOD_MS)
    {
        /* No catch-up burst after a debugger pause. */
        uart_test_last_ms = now;
        UART_SendTest();
        Watchdog_SendStatus();

        if (UART_TEST_ONLY == 0U)
            hx711_pending = (uint8_t)((1U << HX711_CHANNEL_COUNT) - 1U);
    }
    if (hx711_pending != 0U)
        HX711_Service(HAL_GetTick());

    now = HAL_GetTick();
    for (uint8_t index = 0U; index < HX711_CHANNEL_COUNT; ++index)
        Alarm_Advance(index, now);
    Alarm_UpdateOutputs(now);

    if ((uint32_t)(now - led_test_last_ms) >= LED_TEST_PERIOD_MS)
    {
        led_test_last_ms = now;
        HAL_GPIO_TogglePin(GPIOA, GPIO_PIN_5);
    }

    HAL_Delay(1);
    Watchdog_Refresh();
  }
/* USER CODE END 3 */
}

/**
  * @brief System Clock Configuration
  * @retval None
  */
void SystemClock_Config(void)
{
  RCC_OscInitTypeDef RCC_OscInitStruct = {0};
  RCC_ClkInitTypeDef RCC_ClkInitStruct = {0};

  /** Initializes the RCC Oscillators according to the specified parameters
  * in the RCC_OscInitTypeDef structure.
  */
  RCC_OscInitStruct.OscillatorType = RCC_OSCILLATORTYPE_HSI;
  RCC_OscInitStruct.HSIState = RCC_HSI_ON;
  RCC_OscInitStruct.HSICalibrationValue = RCC_HSICALIBRATION_DEFAULT;
  RCC_OscInitStruct.PLL.PLLState = RCC_PLL_NONE;
  if (HAL_RCC_OscConfig(&RCC_OscInitStruct) != HAL_OK)
  {
    Error_Handler();
  }

  /** Initializes the CPU, AHB and APB buses clocks
  */
  RCC_ClkInitStruct.ClockType = RCC_CLOCKTYPE_HCLK|RCC_CLOCKTYPE_SYSCLK
                              |RCC_CLOCKTYPE_PCLK1|RCC_CLOCKTYPE_PCLK2;
  RCC_ClkInitStruct.SYSCLKSource = RCC_SYSCLKSOURCE_HSI;
  RCC_ClkInitStruct.AHBCLKDivider = RCC_SYSCLK_DIV1;
  RCC_ClkInitStruct.APB1CLKDivider = RCC_HCLK_DIV1;
  RCC_ClkInitStruct.APB2CLKDivider = RCC_HCLK_DIV1;

  if (HAL_RCC_ClockConfig(&RCC_ClkInitStruct, FLASH_LATENCY_0) != HAL_OK)
  {
    Error_Handler();
  }
}

/**
  * @brief USART2 Initialization Function
  * @param None
  * @retval None
  */
static void MX_USART2_UART_Init(void)
{

  /* USER CODE BEGIN USART2_Init 0 */

  /* USER CODE END USART2_Init 0 */

  /* USER CODE BEGIN USART2_Init 1 */

  /* USER CODE END USART2_Init 1 */
  huart2.Instance = USART2;
  huart2.Init.BaudRate = 115200;
  huart2.Init.WordLength = UART_WORDLENGTH_8B;
  huart2.Init.StopBits = UART_STOPBITS_1;
  huart2.Init.Parity = UART_PARITY_NONE;
  huart2.Init.Mode = UART_MODE_TX_RX;
  huart2.Init.HwFlowCtl = UART_HWCONTROL_NONE;
  huart2.Init.OverSampling = UART_OVERSAMPLING_16;
  if (HAL_UART_Init(&huart2) != HAL_OK)
  {
    Error_Handler();
  }
  /* USER CODE BEGIN USART2_Init 2 */

  /* USER CODE END USART2_Init 2 */

}

/**
  * @brief GPIO Initialization Function
  * @param None
  * @retval None
  */
static void MX_GPIO_Init(void)
{
  GPIO_InitTypeDef GPIO_InitStruct = {0};
  /* USER CODE BEGIN MX_GPIO_Init_1 */

  /* USER CODE END MX_GPIO_Init_1 */

  /* GPIO Ports Clock Enable */
  __HAL_RCC_GPIOA_CLK_ENABLE();
  __HAL_RCC_GPIOB_CLK_ENABLE();

  /*Configure GPIO pin Output Level */
  HAL_GPIO_WritePin(GPIOA, HX711_1_SCK_Pin|GPIO_PIN_5|HX711_2_SCK_Pin|HX711_3_SCK_Pin, GPIO_PIN_RESET);

  /*Configure GPIO pin Output Level */
  HAL_GPIO_WritePin(GPIOB, LED_GREEN_Pin|LED_YELLOW_Pin|LED_RED_Pin, GPIO_PIN_RESET);

  /*Configure GPIO pin Output Level */
  HAL_GPIO_WritePin(BUZZER_GPIO_Port, BUZZER_Pin, GPIO_PIN_SET);

  /*Configure GPIO pin : HX711_1_DOUT_Pin */
  GPIO_InitStruct.Pin = HX711_1_DOUT_Pin;
  GPIO_InitStruct.Mode = GPIO_MODE_IT_RISING;
  GPIO_InitStruct.Pull = GPIO_NOPULL;
  HAL_GPIO_Init(HX711_1_DOUT_GPIO_Port, &GPIO_InitStruct);

  /*Configure GPIO pins : HX711_1_SCK_Pin PA5 HX711_2_SCK_Pin HX711_3_SCK_Pin */
  GPIO_InitStruct.Pin = HX711_1_SCK_Pin|GPIO_PIN_5|HX711_2_SCK_Pin|HX711_3_SCK_Pin;
  GPIO_InitStruct.Mode = GPIO_MODE_OUTPUT_PP;
  GPIO_InitStruct.Pull = GPIO_NOPULL;
  GPIO_InitStruct.Speed = GPIO_SPEED_FREQ_LOW;
  HAL_GPIO_Init(GPIOA, &GPIO_InitStruct);

  /*Configure GPIO pins : HX711_2_DOUT_Pin HX711_3_DOUT_Pin */
  GPIO_InitStruct.Pin = HX711_2_DOUT_Pin|HX711_3_DOUT_Pin;
  GPIO_InitStruct.Mode = GPIO_MODE_INPUT;
  GPIO_InitStruct.Pull = GPIO_NOPULL;
  HAL_GPIO_Init(GPIOA, &GPIO_InitStruct);

  /*Configure GPIO pins : LED_GREEN_Pin LED_YELLOW_Pin LED_RED_Pin BUZZER_Pin */
  GPIO_InitStruct.Pin = LED_GREEN_Pin|LED_YELLOW_Pin|LED_RED_Pin|BUZZER_Pin;
  GPIO_InitStruct.Mode = GPIO_MODE_OUTPUT_PP;
  GPIO_InitStruct.Pull = GPIO_NOPULL;
  GPIO_InitStruct.Speed = GPIO_SPEED_FREQ_LOW;
  HAL_GPIO_Init(GPIOB, &GPIO_InitStruct);

  /* USER CODE BEGIN MX_GPIO_Init_2 */
  /* Bias unconnected CH2/CH3 DOUT high so an absent module cannot appear ready. */
  GPIO_InitStruct.Pin = HX711_2_DOUT_Pin | HX711_3_DOUT_Pin;
  GPIO_InitStruct.Mode = GPIO_MODE_INPUT;
  GPIO_InitStruct.Pull = GPIO_PULLUP;
  HAL_GPIO_Init(GPIOA, &GPIO_InitStruct);

  /* USER CODE END MX_GPIO_Init_2 */
}

/* USER CODE BEGIN 4 */
/* Queue only; do not parse, delay or transmit from these callbacks. */
void HAL_UART_RxCpltCallback(UART_HandleTypeDef *huart)
{
    if (huart->Instance == USART2)
    {
        uint16_t next = (uint16_t)((uart_rx_head + 1U) % UART_RX_RING_SIZE);
        if (next == uart_rx_tail)
        {
            uart_rx_overflow_count++;
            uart_rx_resync_requested = 1U;
        }
        else
        {
            uart_rx_ring[uart_rx_head] = uart_rx_byte;
            uart_rx_head = next;
        }
        UART_ArmReceive();
    }
}

void HAL_UART_ErrorCallback(UART_HandleTypeDef *huart)
{
    if (huart->Instance == USART2)
    {
        uart_rx_hardware_error_count++;
        uart_rx_last_hal_error = huart->ErrorCode;
        uart_rx_resync_requested = 1U;
        /* HAL ends reception on overrun; do not abort an active reception. */
        UART_ArmReceive();
    }
}

/* USER CODE END 4 */

/**
  * @brief  This function is executed in case of error occurrence.
  * @retval None
  */
void Error_Handler(void)
{
  /* USER CODE BEGIN Error_Handler_Debug */
  /* User can add his own implementation to report the HAL error return state */
  __disable_irq();
  while (1)
  {
  }
  /* USER CODE END Error_Handler_Debug */
}
#ifdef USE_FULL_ASSERT
/**
  * @brief  Reports the name of the source file and the source line number
  *         where the assert_param error has occurred.
  * @param  file: pointer to the source file name
  * @param  line: assert_param error line source number
  * @retval None
  */
void assert_failed(uint8_t *file, uint32_t line)
{
  /* USER CODE BEGIN 6 */
  /* User can add his own implementation to report the file name and line number,
     ex: printf("Wrong parameters value: file %s on line %d\r\n", file, line) */
  /* USER CODE END 6 */
}
#endif /* USE_FULL_ASSERT */
