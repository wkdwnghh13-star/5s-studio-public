"""내장 주제 라이브러리 (Gemini 키가 없거나 실패해도 바로 생성할 수 있게).

`No X for 5 Seconds` 포맷 — 훅 2줄 / 반전 챕터 2줄 / 다음 편 예고 / 컷별 검색어.
검색어는 Pexels·NASA에서 9:16 실사 클립이 잡히는 영어 표현으로만 적는다.
"""

MOODS = ("space", "earth", "physics", "bio", "tech", "climate")

# freq: 앰비언트 패드의 근음 구성 (snd.pad)
MOOD_FREQS = {
    "space": [55.0, 82.41, 110.0, 164.81],
    "earth": [49.0, 73.42, 110.0, 146.83],
    "physics": [61.74, 92.5, 123.47, 185.0],
    "bio": [65.41, 98.0, 130.81, 196.0],
    "tech": [58.27, 87.31, 116.54, 174.61],
    "climate": [51.91, 77.78, 103.83, 155.56],
}

TOPICS = [
    dict(id="no_moon", title="No Moon for 5 Seconds", cat="space", mood="space",
         hook=["NO MOON", "FOR 5 SECONDS"], rev=["TIDES", "STOP"],
         sub="조석이 멈춘 5초 · 62편 기출 주제와 대조 완료",
         banner="MOON 384,400 KM · LIGHT 1.3 s",
         fact="달빛은 1.3초 늦게 꺼지고, 조수는 서서히 멈춘다",
         q={"hook": ["full moon night sky", "moon surface close up"],
            "rev": ["ocean waves aerial", "beach tide slow"],
            "end": ["night sky stars timelapse"]}, nasa="moon"),
    dict(id="no_sun", title="No Sun for 5 Seconds", cat="space", mood="space",
         hook=["NO SUN", "FOR 5 SECONDS"], rev=["TOTAL", "DARKNESS"],
         sub="8분 20초 뒤 도착하는 암전 · 기출 대조 완료",
         banner="LIGHT DELAY 8 MIN 20 s",
         fact="빛은 8분 20초 뒤에 꺼지고, 궤도는 150 km 어긋난다",
         q={"hook": ["sun close up solar flare", "sun surface burning"],
            "rev": ["night city blackout", "milky way sky"],
            "end": ["dark sky stars"]}, nasa="sun"),
    dict(id="no_air", title="No Oxygen for 5 Seconds", cat="earth", mood="earth",
         hook=["NO OXYGEN", "FOR 5 SECONDS"], rev=["SOUND", "DIES FIRST"],
         sub="숨이 아니라 소리가 먼저 멈춘다 · 기출 대조 완료",
         banner="AIR 21% O2 · SOUND NEEDS AIR",
         fact="산소가 없으면 소리도 전달되지 않아 정적이 먼저 온다",
         q={"hook": ["person breathing close up", "clouds sky aerial"],
            "rev": ["empty street silent", "quiet forest mist"],
            "end": ["sky clouds timelapse"]}, nasa="earth"),
    dict(id="no_gravity", title="No Gravity for 5 Seconds", cat="physics", mood="physics",
         hook=["NO GRAVITY", "FOR 5 SECONDS"], rev=["EVERYTHING", "FLOATS"],
         sub="1초에 5m씩 떠오르는 세상 · 기출 대조 완료",
         banner="9.8 m/s² → 0",
         fact="중력이 사라지면 1초에 약 5m씩 위로 가속한다",
         q={"hook": ["astronaut floating", "objects floating slow motion"],
            "rev": ["water droplets floating", "dust particles light"],
            "end": ["space station window"]}, nasa="astronaut"),
    dict(id="no_friction", title="No Friction for 5 Seconds", cat="physics", mood="physics",
         hook=["NO FRICTION", "FOR 5 SECONDS"], rev=["NOTHING", "CAN STOP"],
         sub="멈추려는 모든 것이 미끄러진다 · 기출 대조 완료",
         banner="FRICTION → 0",
         fact="마찰이 사라지면 매듭도 브레이크도 미끄러져 풀린다",
         q={"hook": ["car wheel spinning road", "shoelaces close up"],
            "rev": ["ice skating close", "smooth glass surface"],
            "end": ["night road motion blur"]}, nasa=None),
    dict(id="no_sound", title="No Sound for 5 Seconds", cat="physics", mood="physics",
         hook=["NO SOUND", "FOR 5 SECONDS"], rev=["TOTAL", "SILENCE"],
         sub="세상에서 소리만 지운 5초 · 기출 대조 완료",
         banner="343 m/s → 0",
         fact="소리는 공기 진동이라 공기가 멈추면 함께 사라진다",
         q={"hook": ["concert crowd cheering", "speaker vibration close"],
            "rev": ["quiet empty room", "silent forest fog"],
            "end": ["headphones close up"]}, nasa=None),
    dict(id="no_magnetic", title="No Magnetic Field for 5 Seconds", cat="space", mood="space",
         hook=["NO MAGNET", "FOR 5 SECONDS"], rev=["SOLAR WIND", "HITS EARTH"],
         sub="지구를 지키던 방패가 꺼진다 · 기출 대조 완료",
         banner="SHIELD OFF · 400 km/s",
         fact="자기장이 없으면 태양풍이 대기를 직접 때린다",
         q={"hook": ["aurora borealis timelapse", "earth from space"],
            "rev": ["solar flare plasma", "sun eruption"],
            "end": ["planet space"]}, nasa="aurora"),
    dict(id="all_ice", title="All Ice Melts for 5 Seconds", cat="climate", mood="climate",
         hook=["ALL ICE MELTS", "IN 5 SECONDS"], rev=["SEA LEVEL", "JUMPS"],
         sub="빙하가 한 번에 사라진다 · 기출 대조 완료",
         banner="＋66 m SEA LEVEL",
         fact="전 세계 얼음이 한 번에 녹으면 해수면은 약 66 m 오른다",
         q={"hook": ["glacier aerial", "iceberg calving"],
            "rev": ["flooded city water", "coastline waves"],
            "end": ["ice sea aerial"]}, nasa="glacier"),
    dict(id="no_oceans", title="No Oceans for 5 Seconds", cat="climate", mood="climate",
         hook=["NO OCEANS", "FOR 5 SECONDS"], rev=["HEAT", "SKYROCKETS"],
         sub="지구의 냉각 장치가 사라진다 · 기출 대조 완료",
         banner="OCEAN COOLS 90% OF HEAT",
         fact="바다가 없으면 열이 그대로 쌓여 육지가 타들어간다",
         q={"hook": ["ocean waves aerial", "underwater blue"],
            "rev": ["dry cracked desert", "heat haze road"],
            "end": ["empty desert aerial"]}, nasa=None),
    dict(id="no_rain", title="No Rain for 5 Seconds", cat="climate", mood="climate",
         hook=["NO RAIN", "FOR 5 SECONDS"], rev=["CROPS", "STOP GROWING"],
         sub="하늘에서 물이 오지 않는다 · 기출 대조 완료",
         banner="0 mm · 5 s",
         fact="비가 끊기면 흙 표면이 몇 시간 만에 말라붙는다",
         q={"hook": ["rain falling close up", "storm clouds"],
            "rev": ["dry field crops", "wheat field wind"],
            "end": ["storm sky timelapse"]}, nasa=None),
    dict(id="no_wind", title="No Wind for 5 Seconds", cat="climate", mood="climate",
         hook=["NO WIND", "FOR 5 SECONDS"], rev=["HEAT", "STACKS UP"],
         sub="공기가 통째로 멈춘다 · 기출 대조 완료",
         banner="WIND → 0 m/s",
         fact="바람이 멈추면 도시의 열이 빠져나가지 못한다",
         q={"hook": ["wind grass field", "clouds moving fast"],
            "rev": ["stagnant city haze", "heat shimmer street"],
            "end": ["still lake reflection"]}, nasa=None),
    dict(id="no_clouds", title="No Clouds for 5 Seconds", cat="climate", mood="climate",
         hook=["NO CLOUDS", "FOR 5 SECONDS"], rev=["EARTH", "OVERHEATS"],
         sub="구름이 하얀 담요를 걷어낸다 · 기출 대조 완료",
         banner="ALBEDO 30% → 15%",
         fact="구름이 없으면 햇빛이 그대로 지표에 꽂힌다",
         q={"hook": ["clouds aerial above", "sky clouds timelapse"],
            "rev": ["bare land sun harsh", "desert sun glare"],
            "end": ["clear blue sky"]}, nasa="clouds"),
    dict(id="no_trees", title="No Trees for 5 Seconds", cat="bio", mood="bio",
         hook=["NO TREES", "FOR 5 SECONDS"], rev=["OXYGEN", "DROPS"],
         sub="숲이 한 번에 사라진다 · 기출 대조 완료",
         banner="O2 HALF FROM OCEANS TOO",
         fact="산소의 절반은 바다에서 오고 나머지가 숲에서 온다",
         q={"hook": ["forest aerial green", "tree trunk close"],
            "rev": ["cut forest stumps", "barren hillside"],
            "end": ["forest sunlight"]}, nasa="forest"),
    dict(id="no_bees", title="No Bees for 5 Seconds", cat="bio", mood="bio",
         hook=["NO BEES", "FOR 5 SECONDS"], rev=["FOOD", "COLLAPSES"],
         sub="수분자가 사라진다 · 기출 대조 완료",
         banner="1/3 OF CROPS NEED BEES",
         fact="벌이 없으면 사과·아몬드·커피 같은 작물이 열리지 않는다",
         q={"hook": ["bee flower macro", "honeycomb close up"],
            "rev": ["empty orchard", "fruit trees blossom"],
            "end": ["flower field macro"]}, nasa=None),
    dict(id="no_plankton", title="No Plankton for 5 Seconds", cat="bio", mood="bio",
         hook=["NO PLANKTON", "FOR 5 SECONDS"], rev=["OXYGEN", "HALVES"],
         sub="바다의 산소 공장이 멈춘다 · 기출 대조 완료",
         banner="1 OF 2 BREATHS FROM SEA",
         fact="플랑크톤이 지구 산소의 절반가량을 만든다",
         q={"hook": ["underwater plankton light", "jellyfish underwater"],
            "rev": ["dead coral reef", "empty blue water"],
            "end": ["ocean sunlight underwater"]}, nasa=None),
    dict(id="no_bacteria", title="No Bacteria for 5 Seconds", cat="bio", mood="bio",
         hook=["NO BACTERIA", "FOR 5 SECONDS"], rev=["DIGESTION", "STOPS"],
         sub="몸속 세균까지 사라진다 · 기출 대조 완료",
         banner="39 TRILLION MICROBES",
         fact="장내 세균이 사라지면 소화가 몇 시간 안에 멈춘다",
         q={"hook": ["microscope cells macro", "laboratory petri dish"],
            "rev": ["empty plate table", "hospital corridor"],
            "end": ["microscope science lab"]}, nasa=None),
    dict(id="no_sleep", title="No Sleep for 5 Seconds", cat="bio", mood="bio",
         hook=["NO SLEEP", "FOR 5 SECONDS"], rev=["BRAIN", "SHUTS DOWN"],
         sub="5초만 잠들지 않으면? · 기출 대조 완료",
         banner="EEG FLATLINE 5 s",
         fact="단 5초의 수면 박탈로도 기억 저장이 끊긴다",
         q={"hook": ["person sleeping bed", "alarm clock night"],
            "rev": ["tired eyes close up", "neon night city blur"],
            "end": ["bedroom night lamp"]}, nasa=None),
    dict(id="no_internet", title="No Internet for 5 Seconds", cat="tech", mood="tech",
         hook=["NO INTERNET", "FOR 5 SECONDS"], rev=["THE WORLD", "FREEZES"],
         sub="전 세계 네트워크가 꺼진다 · 기출 대조 완료",
         banner="PACKETS → 0",
         fact="결제·항공·금융이 동시에 멈춰 5초가 하루처럼 느껴진다",
         q={"hook": ["server room lights", "fiber optic cables"],
            "rev": ["empty office screens", "cashier card reader"],
            "end": ["data center corridor"]}, nasa=None),
    dict(id="no_power", title="No Electricity for 5 Seconds", cat="tech", mood="tech",
         hook=["NO POWER", "FOR 5 SECONDS"], rev=["CITIES", "GO DARK"],
         sub="플러그가 전부 뽑힌다 · 기출 대조 완료",
         banner="GRID 0 Hz",
         fact="전력이 끊기면 도시는 1초 만에 별이 보이는 하늘이 된다",
         q={"hook": ["power lines sunset", "electric substation"],
            "rev": ["city skyline blackout", "dark street night"],
            "end": ["night city lights aerial"]}, nasa=None),
    dict(id="no_gps", title="No GPS for 5 Seconds", cat="tech", mood="tech",
         hook=["NO GPS", "FOR 5 SECONDS"], rev=["SHIPS", "GET LOST"],
         sub="위성 신호가 사라진다 · 기출 대조 완료",
         banner="31 SATELLITES OFF",
         fact="GPS가 없으면 선박·항공이 몇 분 만에 항로를 잃는다",
         q={"hook": ["satellite orbit earth", "ship bridge navigation"],
            "rev": ["cargo ship ocean", "airplane cockpit"],
            "end": ["earth from satellite"]}, nasa="satellite"),
    dict(id="no_fire", title="No Fire for 5 Seconds", cat="physics", mood="physics",
         hook=["NO FIRE", "FOR 5 SECONDS"], rev=["METALS", "WON'T WELD"],
         sub="불이 붙지 않는 세상 · 기출 대조 완료",
         banner="IGNITION → 0",
         fact="불이 없으면 철강도 유리도 만들어지지 않는다",
         q={"hook": ["fire flames slow motion", "welding sparks"],
            "rev": ["steel factory furnace", "blacksmith hammer"],
            "end": ["campfire embers"]}, nasa=None),
    dict(id="no_metal", title="No Metal for 5 Seconds", cat="tech", mood="tech",
         hook=["NO METAL", "FOR 5 SECONDS"], rev=["MACHINES", "DISAPPEAR"],
         sub="금속만 지운다면 · 기출 대조 완료",
         banner="Fe · Al · Cu → 0",
         fact="금속이 없으면 배터리·배·비행기·칼이 모두 사라진다",
         q={"hook": ["metal texture macro", "steel mill molten"],
            "rev": ["empty workshop tools", "stone tools close"],
            "end": ["rust metal close up"]}, nasa=None),
    dict(id="no_salt", title="No Salt for 5 Seconds", cat="earth", mood="earth",
         hook=["NO SALT", "FOR 5 SECONDS"], rev=["OCEANS", "STALL"],
         sub="바다의 소금이 사라진다 · 기출 대조 완료",
         banner="3.5% → 0",
         fact="염분이 사라지면 심해 순환이 멈춰 바다가 정체된다",
         q={"hook": ["salt crystals macro", "sea water surface"],
            "rev": ["still ocean horizon", "salt flat desert"],
            "end": ["salt flat aerial"]}, nasa=None),
    dict(id="no_shadows", title="No Shadows for 5 Seconds", cat="physics", mood="physics",
         hook=["NO SHADOWS", "FOR 5 SECONDS"], rev=["DEPTH", "DISAPPEARS"],
         sub="그림자가 없는 세상 · 기출 대조 완료",
         banner="LIGHT EVERYWHERE",
         fact="그림자가 없으면 뇌가 거리를 읽지 못해 계단도 위험해진다",
         q={"hook": ["light rays window", "shadow person wall"],
            "rev": ["bright white room", "fog light beams"],
            "end": ["hard light wall texture"]}, nasa=None),
    dict(id="earth_stops", title="Earth Stopped for 5 Seconds", cat="physics", mood="physics",
         hook=["EARTH STOPS", "FOR 5 SECONDS"], rev=["EVERYTHING", "FLIES EAST"],
         sub="1,600 km/h로 멈추는 행성 · 기출 대조 완료",
         banner="SPIN 1,670 km/h → 0",
         fact="지구가 급정거하면 표면의 모든 것이 시속 1,600 km로 날아간다",
         q={"hook": ["earth rotating space", "planet surface from orbit"],
            "rev": ["storm wind destruction", "waves crashing city"],
            "end": ["earth horizon space"]}, nasa="earth"),
    dict(id="earth_backwards", title="Earth Spun Backwards for 5 Seconds", cat="physics", mood="physics",
         hook=["EARTH SPUN", "BACKWARDS"], rev=["WIND", "AT 3,300 KM/H"],
         sub="자전이 반대로 뒤집힌다 · 기출 대조 완료",
         banner="Δ 3,340 km/h",
         fact="반대로 도는 순간 대기는 상대 속도 3,300 km/h로 때린다",
         q={"hook": ["clouds spinning timelapse", "earth from space night"],
            "rev": ["hurricane satellite", "storm clouds vortex"],
            "end": ["planet orbit"]}, nasa="hurricane"),
    dict(id="no_core", title="No Core for 5 Seconds", cat="space", mood="space",
         hook=["NO CORE", "FOR 5 SECONDS"], rev=["MAGNETIC", "SHIELD DIES"],
         sub="행성의 심장이 멈춘다 · 기출 대조 완료",
         banner="LIQUID Fe → 0",
         fact="외핵 대류가 멈추면 자기장이 꺼지고 대기가 벗겨진다",
         q={"hook": ["lava earth core", "volcano lava flow"],
            "rev": ["aurora solar wind", "mars barren surface"],
            "end": ["molten rock macro"]}, nasa="mars"),
    dict(id="no_atmosphere", title="No Atmosphere for 5 Seconds", cat="earth", mood="earth",
         hook=["NO ATMOSPHERE", "FOR 5 SECONDS"], rev=["SKY", "TURNS BLACK"],
         sub="하늘이 사라진다 · 기출 대조 완료",
         banner="1013 hPa → 0",
         fact="대기가 없으면 낮에도 하늘은 새까맣고 소리도 없다",
         q={"hook": ["sky clouds blue", "mountain summit clouds"],
            "rev": ["moon surface black sky", "space black horizon"],
            "end": ["earth limb atmosphere"]}, nasa="earth"),
    dict(id="no_ozone", title="No Ozone for 5 Seconds", cat="climate", mood="climate",
         hook=["NO OZONE", "FOR 5 SECONDS"], rev=["UV", "BURNS SKIN"],
         sub="자외선 차단막이 사라진다 · 기출 대조 완료",
         banner="UV INDEX 11+",
         fact="오존이 없으면 5초 만에 피부가 화상을 입기 시작한다",
         q={"hook": ["sunlight sky glare", "sunburn skin close"],
            "rev": ["desert sun heat", "dry cracked earth"],
            "end": ["sun flare sky"]}, nasa=None),
    dict(id="permafrost", title="Permafrost Thaws for 5 Seconds", cat="climate", mood="climate",
         hook=["PERMAFROST", "THAWS"], rev=["METHANE", "BURSTS OUT"],
         sub="얼어붙은 땅이 풀린다 · 기출 대조 완료",
         banner="CH4 × 25 WARMING",
         fact="영구동토가 풀리면 갇혀 있던 메탄이 한꺼번에 터져 나온다",
         q={"hook": ["frozen tundra snow", "ice ground melting"],
            "rev": ["mud bubbles swamp", "greenhouse gas plant"],
            "end": ["arctic tundra aerial"]}, nasa=None),
    dict(id="arctic_ice", title="Arctic Ice Gone for 5 Seconds", cat="climate", mood="climate",
         hook=["ARCTIC ICE", "GONE"], rev=["ALBEDO", "CRASHES"],
         sub="하얀 거울이 사라진다 · 기출 대조 완료",
         banner="ALBEDO 80% → 10%",
         fact="얼음이 없으면 햇빛을 반사하지 못해 바다가 열을 빨아들인다",
         q={"hook": ["arctic sea ice aerial", "iceberg blue"],
            "rev": ["dark ocean arctic", "open water polar"],
            "end": ["polar ice drone"]}, nasa="arctic"),
    dict(id="no_amazon", title="No Amazon for 5 Seconds", cat="climate", mood="climate",
         hook=["NO AMAZON", "FOR 5 SECONDS"], rev=["CARBON", "SURGES"],
         sub="지구의 허파가 사라진다 · 기출 대조 완료",
         banner="150 Gt CARBON STORED",
         fact="아마존이 사라지면 저장돼 있던 탄소가 대기로 쏟아진다",
         q={"hook": ["amazon rainforest aerial", "jungle river aerial"],
            "rev": ["deforestation aerial", "burning forest smoke"],
            "end": ["green canopy drone"]}, nasa="amazon"),
    dict(id="no_coral", title="No Coral for 5 Seconds", cat="bio", mood="bio",
         hook=["NO CORAL", "FOR 5 SECONDS"], rev=["FISH", "VANISH"],
         sub="바다의 도시가 사라진다 · 기출 대조 완료",
         banner="25% OF MARINE LIFE",
         fact="산호가 죽으면 바다 생물 4분의 1이 집을 잃는다",
         q={"hook": ["coral reef colorful", "fish school coral"],
            "rev": ["bleached coral white", "empty sandy seabed"],
            "end": ["reef aerial turquoise"]}, nasa=None),
    dict(id="no_insects", title="No Insects for 5 Seconds", cat="bio", mood="bio",
         hook=["NO INSECTS", "FOR 5 SECONDS"], rev=["FOOD WEB", "BREAKS"],
         sub="작은 것들이 사라진다 · 기출 대조 완료",
         banner="80% OF SPECIES",
         fact="곤충이 사라지면 새·물고기·파충류가 먹이를 잃는다",
         q={"hook": ["insect macro leaf", "dragonfly close up"],
            "rev": ["empty field dry", "dead leaves ground"],
            "end": ["butterfly flower macro"]}, nasa=None),
    dict(id="no_satellites", title="No Satellites for 5 Seconds", cat="tech", mood="tech",
         hook=["NO SATS", "FOR 5 SECONDS"], rev=["GPS AND TV", "GO DARK"],
         sub="하늘의 눈이 꺼진다 · 기출 대조 완료",
         banner="6,000+ OBJECTS",
         fact="위성이 없으면 통신·기상·항법이 동시에 어두워진다",
         q={"hook": ["satellite dish array", "orbit earth space"],
            "rev": ["dark control room screens", "antenna array sky"],
            "end": ["earth from space night"]}, nasa="satellite"),
    dict(id="no_flights", title="No Flights for 5 Seconds", cat="tech", mood="tech",
         hook=["NO FLIGHTS", "FOR 5 SECONDS"], rev=["TRADE", "STOPS"],
         sub="공항이 조용해진다 · 기출 대조 완료",
         banner="100,000 FLIGHTS/DAY",
         fact="항공이 멈추면 하루 만에 신선식품과 부품이 끊긴다",
         q={"hook": ["airplane takeoff runway", "airport terminal crowd"],
            "rev": ["empty airport hall", "cargo containers port"],
            "end": ["plane wing clouds"]}, nasa=None),
    dict(id="no_shipping", title="No Ships for 5 Seconds", cat="tech", mood="tech",
         hook=["NO SHIPS", "FOR 5 SECONDS"], rev=["SHELVES", "GO EMPTY"],
         sub="바닷길이 끊긴다 · 기출 대조 완료",
         banner="90% OF TRADE BY SEA",
         fact="배가 멈추면 5일 만에 마트 선반이 비기 시작한다",
         q={"hook": ["container ship aerial", "cargo port cranes"],
            "rev": ["empty store shelves", "warehouse empty"],
            "end": ["ship wake ocean"]}, nasa=None),
    dict(id="no_antibiotics", title="No Antibiotics for 5 Seconds", cat="bio", mood="bio",
         hook=["NO ANTIBIOTICS", "FOR 5 SECONDS"], rev=["INFECTIONS", "WIN"],
         sub="작은 상처가 위험해진다 · 기출 대조 완료",
         banner="1 SIMPLE CUT",
         fact="항생제가 없으면 작은 상처도 패혈증으로 이어질 수 있다",
         q={"hook": ["surgeon operating room", "pill bottle close up"],
            "rev": ["hospital ward bed", "hand bandage close"],
            "end": ["lab microscope blue"]}, nasa=None),
    dict(id="no_seasons", title="No Seasons for 5 Seconds", cat="earth", mood="earth",
         hook=["NO SEASONS", "FOR 5 SECONDS"], rev=["CROPS", "GET CONFUSED"],
         sub="축이 사라진다 · 기출 대조 완료",
         banner="TILT 23.4° → 0",
         fact="자전축이 바로 서면 계절이 사라지고 작물 주기가 깨진다",
         q={"hook": ["season change timelapse", "autumn leaves wind"],
            "rev": ["farm field harvest", "dry crop field"],
            "end": ["forest four seasons"]}, nasa="earth"),
    dict(id="no_night", title="No Night for 5 Seconds", cat="earth", mood="earth",
         hook=["NO NIGHT", "FOR 5 SECONDS"], rev=["SLEEP", "BREAKS"],
         sub="해가 지지 않는다 · 기출 대조 완료",
         banner="SUN NEVER SETS",
         fact="밤이 없으면 수면 리듬이 무너지고 체온 조절도 흔들린다",
         q={"hook": ["sun over horizon", "bright sky daylight"],
            "rev": ["tired person daylight", "city midday crowd"],
            "end": ["sun glare water"]}, nasa=None),
    dict(id="no_stars", title="No Stars for 5 Seconds", cat="space", mood="space",
         hook=["NO STARS", "FOR 5 SECONDS"], rev=["SKY", "GOES EMPTY"],
         sub="하늘에서 별만 지운다 · 기출 대조 완료",
         banner="10^22 STARS → 0",
         fact="별이 없어지면 밤하늘은 완전한 검정만 남는다",
         q={"hook": ["milky way night sky", "star trails timelapse"],
            "rev": ["black sky empty", "dark horizon night"],
            "end": ["galaxy space"]}, nasa="milky way"),
]

BY_ID = {t["id"]: t for t in TOPICS}


def titles() -> list:
    return [t["title"] for t in TOPICS]


def pick(exclude_titles, n=4):
    """중복 제외하고 추천 후보 n개."""
    ex = {str(t).strip().lower() for t in (exclude_titles or [])}
    free = [t for t in TOPICS if t["title"].strip().lower() not in ex]
    if len(free) < n:
        free = TOPICS
    # 카테고리 섞기: 앞쪽 후보는 카테고리가 서로 다르게
    out, used = [], set()
    for t in free:
        if t["cat"] not in used:
            out.append(t)
            used.add(t["cat"])
        if len(out) == n:
            return [dict(t) for t in out]
    for t in free:
        if t not in out:
            out.append(t)
        if len(out) == n:
            break
    return [dict(t) for t in out]


def story(title_or_id: str) -> dict:
    """제목/ID로 스토리 스펙을 만든다 (엔진 입력 형식)."""
    key = (title_or_id or "").strip()
    t = BY_ID.get(key)
    if not t:
        for x in TOPICS:
            if x["title"].strip().lower() == key.lower():
                t = x
                break
    if not t:
        t = TOPICS[0]
    return to_story(t)


def to_story(t: dict) -> dict:
    next_t = BY_ID.get(t.get("next") or "") or _next_of(t)
    return {
        "id": t["id"],
        "title": t["title"],
        "category": t["cat"],
        "mood": t["mood"],
        "hook": list(t["hook"]),
        "hook_note": "",
        "reversal": list(t["rev"]),
        "subtitle": t.get("sub", ""),
        "banner": t.get("banner", ""),
        "fact": t.get("fact", ""),
        "next_title": next_t["title"] if next_t else "No Gravity for 5 Seconds",
        "queries": dict(t["q"]),
        "nasa_query": t.get("nasa"),
        "description": (f"What happens in just 5 seconds without {t['title'].replace('No ','').replace(' for 5 Seconds','')}?\n"
                        f"No fluff. Just 5 seconds.\n"
                        f"#whatif #science #just5seconds #shorts"),
        "tags": ["whatif", "science", "just5seconds", "shorts"],
        "comment": "Which 5-second disaster would you survive? Comment below 👇",
        "source": "catalog",
    }


def _next_of(t: dict):
    i = TOPICS.index(t)
    return TOPICS[(i + 1) % len(TOPICS)]


def full_story(title_or_id: str) -> dict:
    """45.5초 본편 스펙 — Gemini 없이도 7단 사고 설명을 채운다."""
    base = story(title_or_id)
    q = base.get("queries") or {}
    hook_q = list(q.get("hook") or [])
    rev_q = list(q.get("rev") or [])
    end_q = list(q.get("end") or [])
    mood = base.get("mood", "physics")
    pick = lambda i, src: src[i % len(src)] if src else MOOD_FALLBACK_QUERY.get(mood, ["sky clouds"])[i % 2]

    beats = FULL_BEATS.get(mood, FULL_BEATS["physics"])
    chapters = []
    for i, (l1, l2, tag) in enumerate(beats[:7]):
        chapters.append({"lines": [l1, l2], "tag": tag,
                         "queries": [pick(i * 2, hook_q + rev_q + end_q),
                                     pick(i * 2 + 1, rev_q + end_q + hook_q)]})
    rev = [{"lines": [base["reversal"][0], base["reversal"][1]],
            "label": "RETURN", "value": "5 s GAP CLOSED",
            "queries": [pick(0, rev_q + hook_q), pick(1, rev_q + end_q)]},
           {"lines": ["WORLD", "SHIFTED"], "label": "OFFSET", "value": "5 s IS PERMANENT",
            "queries": [pick(2, rev_q + hook_q), pick(3, end_q + rev_q)]},
           {"lines": ["AIR", "SLAMS BACK"], "label": "ATMOSPHERE", "value": "A 5-SECOND PULSE",
            "queries": [pick(4, rev_q + hook_q), pick(5, hook_q + end_q)]}]
    out = dict(base)
    out.update({
        "full": True, "chapters": chapters, "reversal_chapters": rev,
        "opening_queries": [pick(0, hook_q), pick(1, hook_q + end_q)],
        "zero_query": pick(0, end_q + rev_q),
        "end_query": pick(0, end_q + hook_q),
        "next_title": base.get("next_title") or "No Gravity for 5 Seconds",
    })
    return out


MOOD_FALLBACK_QUERY = {
    "space": ["night sky stars", "moon surface close up"],
    "earth": ["aerial clouds earth", "ocean waves aerial"],
    "physics": ["slow motion water drop", "city street motion"],
    "bio": ["forest mist morning", "macro leaf close up"],
    "tech": ["city night traffic", "server room lights"],
    "climate": ["storm clouds timelapse", "dry cracked earth"],
}

# (1줄, 2줄, 태그) — Gemini 실패 시에도 7단이 비지 않게 하는 기본 골격
FULL_BEATS = {
    "space": [("LIGHT", "LAGS", "8 MIN 20 S BEHIND"), ("SKY", "GOES BLACK", "THE DELAY ARRIVES"),
              ("ORBIT", "DRIFTS", "29.8 KM/S × 5 S"), ("MOON", "FADES", "1.3 S LATER"),
              ("TIDES", "STILL", "THE PULL IS GONE"), ("EARTH", "BARELY NOTICES", "5 S IS NOT ENOUGH"),
              ("SIGNAL", "ARRIVES", "THEN IT IS OVER")],
    "earth": [("THE GROUND", "HOLDS", "FIRST SECONDS LOOK CALM"), ("WIND", "STOPS", "THE AIR GOES STILL"),
              ("SOUND", "THINS OUT", "AIR CARRIES IT"), ("DUST", "SETTLES", "NO MOTION LEFT"),
              ("HEAT", "STACKS UP", "NO COOLING AIR"), ("CITIES", "GO QUIET", "5 S OF NOTHING"),
              ("EARTH", "SHRUGS", "THEN IT IS OVER")],
    "physics": [("EVERYTHING", "HOLDS STILL", "RULE BREAKS AT 0.0 S"), ("FORCES", "VANISH", "NO PUSH, NO PULL"),
                ("MACHINES", "KEEP GOING", "NO BRAKES LEFT"), ("WATER", "LIFTS", "SURFACE TENSION LOSES"),
                ("AIR", "THINS", "PRESSURE DROPS"), ("WORLD", "TILTS", "FIVE SECONDS ONLY"),
                ("THEN", "IT RETURNS", "ALL AT ONCE")],
    "bio": [("LUNGS", "NOTICE FIRST", "O2 IS THE CLOCK"), ("BLOOD", "TURNS", "CO2 BUILDS FAST"),
            ("VISION", "NARROWS", "TUNNEL VISION"), ("HEARING", "HUSHES", "BODY PRIORITIZES"),
            ("CELLS", "KEEP BURNING", "NO O2 LEFT"), ("FIVE", "SECONDS", "NOT ENOUGH TO DIE"),
            ("BODY", "CATCHES UP", "GASPING RETURN")],
    "tech": [("POWER", "BLINKS", "GRID IS FRAGILE"), ("SCREENS", "FREEZE", "NO SIGNAL"),
             ("TRAFFIC", "STOPS", "LIGHTS DIE"), ("PHONES", "GO SILENT", "NO TOWERS"),
             ("WATER", "STOPS", "PUMPS CUT"), ("CITIES", "HOLD BREATH", "FIVE SECONDS"),
             ("GRID", "REBOOTS", "SLOWLY")],
    "climate": [("SKY", "CHANGES FIRST", "CLOUDS ARE FAST"), ("WIND", "PICKS UP", "PRESSURE SNAPS"),
                ("RAIN", "STOPS", "THE CYCLE BREAKS"), ("SURFACE", "DRIES", "WATER LEAVES FAST"),
                ("HEAT", "BUILDS", "NO SHADE LEFT"), ("OCEANS", "WAIT", "THEY BARELY MOVE"),
                ("FIVE", "SECONDS", "NOT A DISASTER YET")],
}


def full_story_from_llm(data: dict) -> dict:
    """Gemini 본편 응답 → 엔진 스펙. 7단·3반전을 정확히 맞춘다."""
    base = story_from_llm(data)
    out = full_story(base["title"])
    out.update(base)

    def lines(v, fallback):
        arr = [str(x).upper()[:20] for x in (v or []) if str(x).strip()][:2]
        while len(arr) < 2:
            arr.append(fallback[len(arr)] if len(fallback) > len(arr) else arr[0])
        return arr

    chapters = []
    for i, ch in enumerate((data.get("chapters") or [])[:7]):
        if not isinstance(ch, dict):
            continue
        qs = [str(x) for x in (ch.get("queries") or []) if str(x).strip()][:2]
        fb = out["chapters"][i] if i < len(out["chapters"]) else out["chapters"][-1]
        while len(qs) < 2:
            qs.append(fb["queries"][len(qs)])
        chapters.append({"lines": lines(ch.get("lines"), fb["lines"]),
                         "tag": str(ch.get("tag") or fb["tag"])[:46],
                         # 2026-12-07 — TTS 없는 채널의 정보 전달은 이 한 줄이 담당한다.
                         "note": str(ch.get("note") or "")[:72],
                         "queries": qs})
    while len(chapters) < 7:
        chapters.append(out["chapters"][len(chapters)])
    out["chapters"] = chapters

    revs = []
    for i, rv in enumerate((data.get("reversal_chapters") or data.get("reversal") or [])[:3]):
        if not isinstance(rv, dict):
            continue
        fb = out["reversal_chapters"][i]
        qs = [str(x) for x in (rv.get("queries") or []) if str(x).strip()][:2]
        while len(qs) < 2:
            qs.append(fb["queries"][len(qs)])
        revs.append({"lines": lines(rv.get("lines"), fb["lines"]),
                     "label": str(rv.get("label") or fb["label"])[:22],
                     "value": str(rv.get("value") or fb["value"])[:24],
                     "note": str(rv.get("note") or "")[:72],
                     "queries": qs})
    while len(revs) < 3:
        revs.append(out["reversal_chapters"][len(revs)])
    out["reversal_chapters"] = revs

    oq = [str(x) for x in (data.get("opening_queries") or []) if str(x).strip()][:2]
    while len(oq) < 2:
        oq.append(out["opening_queries"][len(oq)])
    out["opening_queries"] = oq
    out["hook_note"] = str(data.get("hook_note") or "")[:72]
    out["zero_query"] = str(data.get("zero_query") or out["zero_query"])[:60]
    out["end_query"] = str(data.get("end_query") or out["end_query"])[:60]
    out["full"] = True
    out["source"] = "gemini"
    return out


def story_from_llm(data: dict) -> dict:
    """Gemini 응답을 엔진 스펙으로 정규화. 빠진 값은 제목 기반 기본값."""
    title = str(data.get("title") or "No Sun for 5 Seconds").strip()
    hook = [str(x).upper()[:18] for x in (data.get("hook") or [])][:2]
    while len(hook) < 2:
        hook.append("FOR 5 SECONDS" if not hook else hook[0])
    rev = [str(x).upper()[:18] for x in (data.get("reversal") or [])][:2]
    while len(rev) < 2:
        rev.append("EVERYTHING" if not rev else rev[0])
    q = data.get("queries") or {}
    queries = {
        "hook": [str(x) for x in (q.get("hook") or [])][:3] or ["space earth", "sky timelapse"],
        "rev": [str(x) for x in (q.get("rev") or [])][:3] or ["storm clouds", "dark sky"],
        "end": [str(x) for x in (q.get("end") or [])][:3] or ["night sky stars"],
    }
    return {
        "id": str(data.get("id") or title.lower().replace(" ", "_")),
        "title": title,
        "category": str(data.get("category") or "physics"),
        "mood": str(data.get("mood") or data.get("category") or "physics")
        if (data.get("mood") or data.get("category")) in MOODS else "physics",
        "hook": hook,
        "hook_note": str(data.get("hook_note") or "")[:72],
        "reversal": rev,
        "subtitle": str(data.get("subtitle") or "")[:80],
        "banner": str(data.get("banner") or "")[:40],
        "fact": str(data.get("fact") or "")[:160],
        "next_title": str(data.get("next_title") or "No Gravity for 5 Seconds")[:48],
        "queries": queries,
        "nasa_query": data.get("nasa_query") or None,
        "description": str(data.get("description") or "")[:900],
        "tags": [str(x) for x in (data.get("tags") or [])][:12],
        "comment": str(data.get("comment") or "Which 5-second disaster would you survive? Comment below 👇")[:200],
        "source": "gemini",
    }
