const copy = {
  skip: ["Skip to experiment", "Անցնել փորձին"],
  lab: ["Autonomous Lab", "Ինքնավար լաբ"],
  allOff: ["All pumps off", "Անջատել պոմպերը"],
  new: ["New experiment", "Նոր փորձ"],
  experiments: ["Experiments", "Փորձեր"],
  deleteChat: ["Delete chat", "Ջնջել չատը"],
  confirmDelete: ["Delete “{title}” from chat history? The experiment journal and results will be kept.", "Ջնջե՞լ «{title}» չատը պատմությունից։ Փորձի մատյանն ու արդյունքները կպահպանվեն։"],
  finishBeforeDelete: ["Finish or stop this experiment before deleting its chat.", "Չատը ջնջելու համար նախ ավարտիր կամ կանգնեցրու փորձը։"],
  releaseBeforeDelete: ["End the instrument session to delete its chat.", "Այս չատը ջնջելու համար նախ ավարտիր սարքերի աշխատաշրջանը։"],
  chatDeleted: ["Chat deleted.", "Չատը ջնջված է։"],
  chatQueued: ["Removed from this browser. The shared history will update when the lab service is upgraded.", "Չատը հեռացվեց այս դիտարկիչից։ Ընդհանուր պատմությունը կթարմացվի լաբի ծառայության թարմացումից հետո։"],
  instruments: ["Instruments", "Սարքեր"],
  researchQuestion: ["Lab request", "Առաջադրանք"],
  goalPrompt: ["Describe an experiment, a pump run, a head movement, or what to find on the slide.", "Նկարագրիր փորձը, պոմպի աշխատանքը, գլխիկի շարժումը կամ այն, ինչ ուզում ես գտնել ապակու վրա։"],
  useExample: ["Drying-drop example", "Կաթիլի չորացման օրինակ"],
  useMoveExample: ["Head movement example", "Գլխիկի շարժման օրինակ"],
  moveExample: ["Raise the head by 5 mm. Keep X and Y unchanged. Preview the path.", "Գլխիկը 5 մմ բարձրացրու։ X-ն ու Y-ը թող նույնը։ Նախ ցույց տուր ուղին։"],
  example: [
    "How does a drop’s visible footprint change as it dries?",
    "Ինչպե՞ս է փոխվում սլայդի վրա կաթիլի զբաղեցրած տեսանելի մակերեսը չորացման ընթացքում։",
  ],
  cyclePreview: ["Preview four-pump cycle", "Դիտել չորս պոմպերի ցիկլը"],
  cycleSpeedHeading: ["Run speeds", "Փորձի շարժման արագությունները"],
  continueSetup: ["Continue", "Շարունակել"],
  oneDropSettings: ["One-drop settings for this run", "Մեկ կաթիլի կարգավորումներն այս փորձի համար"],
  material: ["Material", "Նյութ"],
  oneDrop: ["One drop", "Մեկ կաթիլ"],
  timedPulse: ["Timed pulse", "Տրված տևողությամբ իմպուլս"],
  positiveDuration: ["Enter a duration greater than zero.", "Մուտքագրիր զրոյից մեծ տևողություն։"],
  materialRequired: ["Enter the material in this pump.", "Մուտքագրիր այս պոմպի նյութը։"],
  positiveSpeed: ["Enter a speed greater than zero.", "Մուտքագրիր զրոյից մեծ արագություն։"],
  cancel: ["Cancel", "Չեղարկել"],
  cycleHome: ["Go home", "Գնալ տուն"],
  xy_mm_s: ["XY travel speed (mm/s)", "XY շարժման արագություն (մմ/վ)"],
  z_mm_s: ["Z lift/lower speed (mm/s)", "Z բարձրացման և իջեցման արագություն (մմ/վ)"],
  cycleNozzle: ["Position the nozzle", "Դիրքավորել տպիչի ծայրը"],
  cycleRaman: ["Position the Raman head", "Դիրքավորել Ռամանի գլխիկը"],
  cycleReturn: ["Return home", "Վերադառնալ տուն"],
  cycleLift: ["Lift before changing tools", "Բարձրանալ մինչև գործիքը փոխելը"],
  cyclePump: ["Pump {n}", "Պոմպ {n}"],
  cycleCapture: ["Capture a stereo pair after arrival", "Դիրքին հասնելուց հետո նկարել զույգ կադր"],
  cyclePathUnknown: ["Printer path unavailable", "Տպիչի ուղին հասանելի չէ"],
  cycleTool: ["Tool target", "Գործիքի թիրախ"],
  cycleDose: ["After arrival · Pump", "Դիրքին հասնելուց հետո · պոմպ"],
  cycleApprove: ["Approve the full cycle", "Հաստատել ամբողջ ցիկլը"],
  cyclePrinterOffline: ["Planned stops only. Refresh after the printer reconnects to check the path from its actual position.", "Ցուցադրված են նախատեսված դիրքերը։ Տպիչը միանալուց հետո թարմացրու՝ ընթացիկ դիրքից ուղին ստուգելու համար։"],
  cycleDosingLocked: ["Automatic dispensing is disabled on this service.", "Այս ծառայությունում ավտոմատ դոզավորումն անջատված է։"],
  cycleWorkingZ: ["The dispensing height must match the calibrated working height for each selected outlet.", "Դոզավորման բարձրությունը պետք է համապատասխանի ընտրված յուրաքանչյուր ելքի կալիբրացված աշխատանքային բարձրությանը։"],
  cyclePumpUnavailable: ["The pump controller must confirm the selected channels and pulse settings.", "Պոմպերի կարգավորիչը պետք է հաստատի ընտրված ալիքներն ու իմպուլսների պարամետրերը։"],
  cyclePulseUnsupported: ["The pump controller cannot deliver the requested pulse settings.", "Պոմպերի կարգավորիչը չի կարող կատարել նշված պարամետրերով իմպուլսը։"],
  cycleCameraUnavailable: ["The registered stereo cameras are unavailable.", "Կալիբրացված զույգ տեսախցիկներն անհասանելի են։"],
  makePlan: ["Prepare plan", "Կազմել պլան"],
  operatorInput: ["Operator input", "Պահանջվում է քո պատասխանը"],
  answer: ["Your answer", "Քո պատասխանը"],
  sendAnswer: ["Send answer", "Ուղարկել պատասխանը"],
  plan: ["Experiment plan", "Փորձի պլան"],
  evidence: ["Stereo observations", "Զույգ տեսախցիկների դիտարկումներ"],
  report: ["Experiment report", "Փորձի ամփոփում"],
  journal: ["Run journal", "Փորձի մատյան"],
  assistant: ["Photonics Assistant", "Ֆոտոնիկայի օգնական"],
  message: ["Ask about this run or request a movement", "Հարցրու փորձի մասին կամ գրիր՝ ինչպես շարժել գլխիկը"],
  send: ["Send", "Ուղարկել"],
  operator: ["You", "Դու"],
  simulation: ["Simulation", "Մոդելավորում"],
  hardware: ["Hardware", "Իրական սարքեր"],
  fixture: ["Offline fixture", "Անցանց օրինակ"],
  camera: ["Stereo cameras", "Զույգ տեսախցիկներ"],
  cameras: ["Stereo cameras", "Զույգ տեսախցիկներ"],
  vision: ["Vision", "Պատկերի վերլուծություն"],
  printer: ["Printer", "Տպիչ"],
  pump: ["Pumps", "Պոմպեր"],
  pumps: ["Pumps", "Պոմպեր"],
  raman: ["Raman", "Ռաման"],
  ramanXY: ["Raman head X/Y (mm)", "Ռամանի գլխիկի X/Y (մմ)"],
  available: ["Available", "Հասանելի է"],
  telemetryOnly: ["Position connected", "Դիրքի տվյալները հասանելի են"],
  printerLogin: ["Sign in for motion", "Մուտք գործել՝ տպիչը շարժելու համար"],
  printerLoginPending: ["Complete printer sign-in in the Windows console. If it says “Access granted. Press Return”, press Enter.", "Ավարտիր մուտքը Windows-ի հրամանային պատուհանում։ Եթե տեսնում ես «Access granted. Press Return», սեղմիր Enter։"],
  printerLoginConnected: ["Printer sign-in is active.", "Տպիչի մուտքն ակտիվ է։"],
  camerasDetected: ["Detected · stereo unverified", "Հայտնաբերված է · ստերեոզույգը չի ստուգվել"],
  spectrometerDetected: ["Detected · acquisition unavailable", "Հայտնաբերված է · սպեկտրի գրանցումն անհասանելի է"],
  unavailable: ["Unavailable", "Անհասանելի է"],
  unknown: ["Unknown", "Անհայտ է"],
  connected: ["Connected", "Միացված է"],
  offline: ["Offline", "Անջատված է"],
  simulated: ["Simulated", "Մոդելավորված է"],
  planning: ["Planning", "Կազմվում է պլան"],
  awaiting_approval: ["Awaiting approval", "Սպասում է հաստատման"],
  running: ["Running", "Ընթացքի մեջ է"],
  paused: ["Paused", "Դադարեցված է"],
  question: ["Needs your input", "Սպասում է քո պատասխանին"],
  completed: ["Completed", "Ավարտված է"],
  stopped: ["Stopped", "Կանգնեցված է"],
  blocked: ["Blocked", "Արգելակված է"],
  resume: ["Resume", "Շարունակել"],
  pause: ["Pause", "Դադարեցնել"],
  stop: ["Stop run", "Կանգնեցնել փորձը"],
  approve: ["Approve revision", "Հաստատել տարբերակը"],
  approveMove: ["Approve move", "Հաստատել շարժումը"],
  ramanDestination: ["Raman spot target (Z is printer height)", "Ռամանի կետի թիրախը (Z-ը տպիչի բարձրությունն է)"],
  outletDestination: ["Pump {n} outlet target (Z is printer height)", "Պոմպ {n} · ելքի թիրախը (Z-ը տպիչի բարձրությունն է)"],
  desk_open: ["Instrument desk open", "Սարքերի կառավարումը բաց է"],
  pumpDesk: ["Reserved by instrument controls", "Կառավարվում է սարքերի բաժնից"],
  reopenDesk: ["Return to instrument controls", "Վերադառնալ սարքերի կառավարմանը"],
  endDesk: ["End instrument session", "Ավարտել սարքերի աշխատաշրջանը"],
  endingDesk: ["Ending instrument session…", "Սարքերի աշխատաշրջանն ավարտվում է…"],
  endedDesk: ["Instrument session ended.", "Սարքերի աշխատաշրջանն ավարտվեց։"],
  deskReservation: ["Instrument controls are using the lab. Return to instrument controls or end the instrument session to start a new experiment.", "Սարքերի կառավարման բաժինը զբաղեցրել է լաբորատորիան։ Կարող ես վերադառնալ այդ բաժին կամ ավարտել աշխատաշրջանը՝ նոր փորձ սկսելու համար։"],
  deskWait: ["Wait for the active instrument request to finish.", "Սպասիր, մինչև սարքի ընթացիկ հրամանն ավարտվի։"],
  deskFinishAction: ["Finish the current action or use the desk stop/return controls first.", "Վերադարձիր սարքերի կառավարման բաժին։ Այնտեղ ավարտիր ընթացիկ գործողությունը կամ օգտագործիր կանգնեցնելու կամ վերադարձի կոճակը։"],
  deskEndUnconfirmed: ["The service could not confirm that the instrument session ended.", "Ծառայությունը չհաստատեց սարքերի աշխատաշրջանի ավարտը։"],
  instrumentControls: ["All instrument controls", "Սարքերի բոլոր գործողությունները"],
  cameraReplay: ["Simulated camera scene", "Տեսախցիկների նմանակման տեսարան"],
  slideReplay: ["Slide with three drops", "Ապակի՝ երեք կաթիլով"],
  markedReplay: ["Marked cylinder", "Նշագրված գլան"],
  originalReplay: ["Original cylinder", "Սկզբնական գլան"],
  homePreview: ["Preview home", "Դիտել տան դիրքի ուղին"],
  detectGlass: ["Detect glass", "Գտնել ապակին"],
  detectDrops: ["Detect drops", "Գտնել կաթիլները"],
  pumpPreview: ["Preview pump run", "Նախադիտել պոմպի աշխատանքը"],
  approvePump: ["Approve pump run", "Հաստատել պոմպի գործարկումը"],
  pumpPower: ["Power (%)", "Հզորություն (%)"],
  pumpDirection: ["Direction", "Ուղղություն"],
  forward: ["Forward", "Առաջ"],
  reverse: ["Reverse", "Հետ"],
  pumpSeconds: ["Duration (s)", "Տևողություն (վ)"],
  checkOutlet: ["Check the selected pump’s inlet and outlet before approval.", "Հաստատելուց առաջ ստուգիր ընտրված պոմպի մուտքն ու ելքը։"],
  glassCenter: ["Glass center", "Ապակու կենտրոն"],
  prepareMotion: ["Clear bed compensation and preview", "Անջատել սեղանի փոխհատուցումն ու դիտել ուղին"],
  refreshMotion: ["Refresh motion preview", "Թարմացնել շարժման նախադիտումը"],
  motionPreview: ["Movement preview", "Շարժման նախադիտում"],
  manual_move: ["Head movement", "Գլխիկի շարժում"],
  printerCoordinates: ["Printer coordinates", "Տպիչի կոորդինատներ"],
  position: ["Position (mm)", "Դիրք (մմ)"],
  dispenses: ["Dispenses", "Դոզավորումների քանակ"],
  "Printer confirmed the requested head position.": ["Printer confirmed the requested head position.", "Տպիչը հաստատեց գլխիկի վերջնական դիրքը։"],
  noDispense: ["Dispensing is excluded from this move.", "Այս շարժման ընթացքում դոզավորում նախատեսված չէ։"],
  motionLocked: ["Physical movement is disabled on this service. You can review the path.", "Այս ծառայությունում տպիչի շարժումն անջատված է։ Կարող ես դիտել ուղին։"],
  refreshToMove: ["Movement is now enabled. Refresh the preview to review the path from the current position.", "Շարժումն այժմ միացված է։ Թարմացրու նախադիտումը՝ ընթացիկ դիրքից ուղին ստուգելու համար։"],
  motionUnknown: ["Waiting for the printer’s motion status.", "Սպասում ենք տպիչի շարժման վիճակին։"],
  bedMeshPreview: ["Bed compensation was active at preview time. This path is indicative. Refresh the preview after clearing compensation.", "Նախադիտման պահին սեղանի բարձրության շտկումը միացված էր։ Ուղին մոտավոր է։ Շտկումն անջատելուց հետո թարմացրու նախադիտումը։"],
  revision: ["Revision", "Տարբերակ"],
  run: ["Run", "Փորձ"],
  noRuns: ["No experiments yet", "Դեռ փորձեր չկան"],
  nextDue: ["Next scheduled step", "Հաջորդ քայլը"],
  seenAt: ["Captured", "Նկարված է"],
  none: ["None", "Չկա"],
  required_capabilities: ["Required capabilities", "Պահանջվող հնարավորություններ"],
  limits: ["Operating limits", "Գործառնական սահմաններ"],
  strategy: ["Observation strategy", "Դիտարկման եղանակ"],
  delegated: ["Scientist may decide", "Գիտնականին վստահված որոշումներ"],
  objective: ["Objective", "Նպատակ"],
  routes: ["Motion paths", "Շարժման ուղիներ"],
  dose: ["Dispense", "Դոզավորում"],
  target_xy: ["Target X/Y (mm)", "Թիրախ X/Y (մմ)"],
  calibration_revision: ["Calibration revision", "Կալիբրացման տարբերակ"],
  revision_reason: ["Reason for revision", "Փոփոխության պատճառ"],
  expected_xy: ["Expected center (mm)", "Նախատեսված կենտրոն (մմ)"],
  observed_xy: ["Observed center (mm)", "Չափված կենտրոն (մմ)"],
  capture: ["Observation", "Դիտարկում"],
  reference: ["Slide reference", "Սլայդի ֆոն"],
  observation: ["Drop observation", "Կաթիլի դիտարկում"],
  latest: ["Latest", "Վերջինը"],
  review: ["Review", "Ստուգել"],
  blue: ["Blue", "Կապույտ"],
  clear: ["Clear", "Թափանցիկ"],
  yellow: ["Yellow", "Դեղին"],
  one_view: ["Seen in one camera", "Երևում է մեկ կադրում"],
  reflection: ["Possible reflection", "Հնարավոր անդրադարձ"],
  ambiguous: ["Several possible matches", "Մի քանի հնարավոր համընկնում"],
  appearance: ["Appearance differs between views", "Տեսքը երկու կադրում տարբեր է"],
  matched: ["Matched", "Համընկնում"],
  ok: ["Usable", "Կիրառելի է"],
  uncertain: ["Uncertain", "Անորոշ է"],
  quality: ["Image quality", "Պատկերի որակ"],
  plannedMarker: ["＋ Planned center", "＋ Նախատեսված կենտրոն"],
  observedMarker: ["◯ Observed candidate", "◯ Հայտնաբերված կետ"],
  drop: ["Drop", "Կաթիլ"],
  match: ["Match", "Համընկնում"],
  footprint: ["Footprint (mm²)", "Մակերես (մմ²)"],
  center: ["Bed X/Y (mm)", "Սեղանի X/Y (մմ)"],
  perCamera: ["Camera", "Տեսախցիկ"],
  noDrops: ["No drop candidates in this pair.", "Այս զույգ պատկերներում կաթիլ չի հայտնաբերվել։"],
  referenceOnly: ["Slide reference before deposition", "Սլայդը մինչև կաթիլի տեղադրումը"],
  captureTime: ["Observation time", "Դիտարկման ժամանակ"],
  original: ["Open original frame", "Բացել սկզբնական կադրը"],
  details: ["Details", "Մանրամասներ"],
  additional: ["Additional approved settings", "Հաստատման այլ կարգավորումներ"],
  pending: ["Processing…", "Մշակվում է…"],
  unreachable: [
    "Lab service unreachable. Displaying the last response.",
    "Լաբի ծառայությունն անհասանելի է։ Ցուցադրված է վերջին ստացված վիճակը։",
  ],
  refreshFailed: ["Could not refresh the experiment.", "Փորձի վիճակը չհաջողվեց թարմացնել։"],
  readFailed: ["Request failed", "Հարցումն անհաջող էր"],
  noEvents: ["No events recorded yet.", "Մատյանը դեռ դատարկ է։"],
  summary: ["Summary", "Ամփոփում"],
  reason: ["Reason", "Պատճառ"],
  limitations: ["Limitations", "Սահմանափակումներ"],
  change_mm2: ["Footprint change (mm²)", "Մակերեսի փոփոխություն (մմ²)"],
  observations: ["Observations", "Դիտարկումներ"],
  first_area_mm2: ["First measured area (mm²)", "Սկզբնական մակերես (մմ²)"],
  last_area_mm2: ["Last measured area (mm²)", "Վերջին մակերես (մմ²)"],
  deposition_interval: ["Deposition interval", "Կաթիլի տեղադրման միջակայք"],
  dryDisclaimer: [
    "Visible footprint alone cannot establish complete dryness.",
    "Միայն տեսանելի մակերեսով հնարավոր չէ հաստատել լրիվ չորանալը։",
  ],
  yes: ["Yes", "Այո"],
  no: ["No", "Ոչ"],
  noValue: ["Unmeasured", "Չափված չէ"],
  time: ["Time", "Ժամանակ"],
  seconds: ["Seconds", "Վայրկյաններ"],
  power_pct: ["Power (%)", "Հզորություն (%)"],
  channel: ["Channel", "Ալիք"],
  pump_channel: ["Pump channel", "Պոմպի ալիք"],
  leg: ["Leg", "Ուղու մաս"],
  approach: ["Approach", "Մոտեցում"],
  return: ["Return", "Վերադարձ"],
  target: ["Target", "Թիրախ"],
  steps: ["Steps", "Քայլեր"],
  duration_s: ["Duration (s)", "Տևողություն (վ)"],
  waypoints: ["Waypoints", "Ուղու կետեր"],
  equipmentChecks: ["Equipment checks", "Սարքերի ստուգում"],
  registeredPair: ["Capture registered pair", "Նկարել սեղանի կոորդինատներին կապակցված զույգ կադր"],
  rehearsalPreview: ["Preview pump-off rehearsal", "Դիտել փորձնական շարժման ուղին՝ անջատված պոմպերով"],
  pumpOffRoute: ["Pumps off throughout this route", "Պոմպերն անջատված են ամբողջ ուղու ընթացքում"],
  offlineTools: ["Offline tools", "Անցանց գործիքներ"],
  footprintCsv: ["Download footprint measurements (CSV)", "Ներբեռնել մակերեսի չափումները (CSV)"],
  elapsed: ["Since observed deposition", "Կաթիլը նկատելուց անցած ժամանակը"],
  elapsed_interval_s: ["Elapsed interval (s)", "Անցած ժամանակի միջակայք (վ)"],
  capture_time_range: ["Capture time range", "Նկարահանման ժամանակահատված"],
  syntheticButton: ["Generate synthetic Raman spectrum", "Ստեղծել Ռամանի սինթետիկ սպեկտր"],
  csv: ["Download synthetic spectrum (CSV)", "Ներբեռնել սինթետիկ սպեկտրը (CSV)"],
  offAck: ["All-off command acknowledged", "Պոմպերն անջատելու հրամանն ընդունված է"],
  previewFrame: ["Planning reference", "Պլանավորման սկզբնական նկար"],
  inspectRoute: ["Preview path to observed center", "Դիտել հայտնաբերված կենտրոնի ուղին"],
  reconcile: ["Record inspection and close run", "Գրանցել ստուգումը և փակել փորձը"],
  inspection: ["Describe what you verified at the instrument", "Նկարագրիր սարքի մոտ ստուգածդ վիճակը"],
  path: ["Path", "Ուղի"],
  start: ["Start", "Սկիզբ"],
  end: ["End", "Վերջ"],
  settings: ["Plan details", "Պլանի մանրամասներ"],
  runSteps: ["Motion and dose", "Շարժում և դոզավորում"],
  footprintSeries: ["Measured footprint over time", "Տեսանելի մակերեսի չափումներն ըստ ժամանակի"],
  awaitingImages: [
    "The first pair appears after the planning capture.",
    "Առաջին զույգ պատկերները կերևան պլանավորման նկարահանումից հետո։",
  ],
  retarget: ["Inspect center", "Ստուգել կենտրոնը"],
  max_dispenses: ["Maximum dispenses", "Դոզավորումների առավելագույն թիվ"],
  reference_images: ["Reference images", "Սկզբնական զույգ նկարներ"],
  channels: ["Channels", "Ալիքներ"],
  provider: ["Decision provider", "Որոշման աղբյուր"],
  when: ["At", "Ժամը"],
  events: ["Events", "Իրադարձություններ"],
  conversation: ["Assistant conversation", "Զրույց օգնականի հետ"],
  step_result: ["Result", "Արդյունք"],
  step_requested: ["Requested", "Պահանջված քայլ"],
  step_failed: ["Failed", "Քայլը ձախողվեց"],
  interpret: ["Scientist decision", "Գիտնականի որոշում"],
  observe: ["Capture pair", "Զույգ նկարահանում"],
  dispense: ["Dispense", "Դոզավորում"],
  created: ["Experiment created", "Փորձը ստեղծվել է"],
  approveEvent: ["Approval", "Հաստատում"],
  all_off_requested: ["All-off requested", "Պոմպերի անջատման հրաման"],
  all_off_reply: ["Pump reply", "Պոմպի պատասխան"],
  synthetic_spectrum: ["Synthetic spectrum", "Սինթետիկ սպեկտր"],
  stage: ["Stage", "Փուլ"],
  result: ["Result", "Արդյունք"],
  inspection_return: ["Return from inspection", "Վերադարձ ստուգումից"],
  preview_retarget: ["Revised path", "Վերանայված ուղի"],
  usable_pairs: ["Usable pairs", "Կիրառելի զույգեր"],
  workstation: ["Lab workstation", "Լաբի աշխատակայան"],
  mode: ["Mode", "Ռեժիմ"],
  service: ["Service", "Ծառայություն"],
  loading: ["Connecting…", "Միացում…"],
  runIssue: ["Run issue", "Փորձի խնդիր"],
  max_duration_s: ["Maximum duration (s)", "Առավելագույն տևողություն (վ)"],
  max_observations: ["Maximum observations", "Դիտարկումների առավելագույն թիվ"],
  settled: ["Saved", "Պահպանված է"],
};
const $ = (id) => document.getElementById(id);
const read = (key) => {
  try {
    return localStorage.getItem("photonics." + key);
  } catch {
    return null;
  }
};
const save = (key, value) => {
  try {
    localStorage.setItem("photonics." + key, value || "");
  } catch {}
};
let lang = read("lang") === "hy" ? "hy" : "en";
let pendingSetup = null;
const linkedRun = new URL(window.location.href).searchParams.get("run");
let current = /^[a-f0-9]{32}$/.test(linkedRun || "") ? linkedRun : read("run") || "",
  selected = null,
  runList = [],
  lab = null,
  serverDeletesChats = false,
  retryChatDeletesAt = 0;
let statusCheckedAt = 0,
  generation = 0,
  writing = false,
  connected = false,
  polling = false,
  refreshAfterPoll = false,
  openingPrinterLogin = false,
  endingDesk = "",
  captureChoice = "latest",
  selectedSpot = "",
  lastView = "";
const t = (key) => copy[key]?.[lang === "hy" ? 1 : 0] ?? key.replaceAll("_", " ");
const locale = () => (lang === "hy" ? "hy-AM" : "en-GB");
const el = (name, text, className) => {
  const n = document.createElement(name);
  if (text !== undefined) n.textContent = text;
  if (className) n.className = className;
  return n;
};
const numeric = (n) => typeof n === "number" && Number.isFinite(n);
const point = (p) => Array.isArray(p) && p.length >= 2 && numeric(p[0]) && numeric(p[1]);
const xy = (p) =>
  point(p)
    ? p
        .slice(0, 2)
        .map((n) => n.toFixed(2))
        .join(" / ")
    : "—";
const timestamp = (value) => {
  if (value == null || value === "") return "—";
  const d = new Date(typeof value === "number" && Math.abs(value) < 1e12 ? value * 1000 : value);
  if (Number.isNaN(d.getTime())) return String(value);
  return new Intl.DateTimeFormat(locale(), {
    month: "short",
    day: "numeric",
    hour: "2-digit",
    minute: "2-digit",
    second: "2-digit",
  }).format(d);
};
const human = (key) => (copy[key] ? t(key) : String(key).replaceAll("_", " "));
const btn = (label, fn) => {
  const b = el("button", label);
  b.type = "button";
  b.addEventListener("click", fn);
  return b;
};
function show(id, on) {
  $(id).hidden = !on;
}
function setAlert(message) {
  const key = ["deskReservation", "deskWait", "deskFinishAction"].find(k => copy[k].includes(message))
    || (pumpDeskReserved() && message === "The lab is reserved. Finish or stop the active experiment before starting another." ? "deskReservation" : "");
  $("alerts").dataset.deskMessage = key;
  $("alerts").textContent = key ? t(key) : message || "";
  show("alerts", Boolean(message));
}
function notice(message, translationKey) {
  if (translationKey) $("notice").dataset.t = translationKey;
  else delete $("notice").dataset.t;
  $("notice").textContent = message || "";
  show("notice", Boolean(message));
}
function artifact(path) {
  if (
    typeof path !== "string" ||
    !path ||
    path.startsWith("/") ||
    path.includes("\\") ||
    path.split("/").some((s) => s === ".." || s === ".")
  )
    return "";
  return "/artifacts/" + path.split("/").map(encodeURIComponent).join("/");
}
function spec(value) {
  if (value === null || value === undefined) return el("span", t("noValue"));
  if (Array.isArray(value)) {
    if (value.length === 0) return el("span", "—");
    if (value.every(numeric)) return el("span", value.map((n) => +n.toFixed(3)).join(", "), "coordinate");
    const l = el("ol", undefined, "sequence");
    for (const item of value) {
      const li = el("li");
      li.append(spec(item));
      l.append(li);
    }
    return l;
  }
  if (typeof value === "object") return fields(value);
  if (typeof value === "boolean") return el("span", t(value ? "yes" : "no"));
  return el("span", typeof value === "string" && copy[value] ? t(value) : String(value));
}
function fields(object) {
  const dl = el("dl", undefined, "key-values");
  for (const [key, v] of Object.entries(object || {})) {
    const row = el("div", undefined, "kv"),
      desc = el("dd");
    desc.append(spec(v));
    row.append(el("dt", human(key)), desc);
    dl.append(row);
  }
  return dl;
}
function entryDetails(summary, node) {
  const d = el("details");
  d.append(el("summary", summary), node);
  return d;
}
async function api(path, payload, method = payload ? "POST" : "GET") {
  const response = await fetch(path, {
    cache: "no-store",
    method,
    ...(payload
      ? { headers: { "Content-Type": "application/json" }, body: JSON.stringify(payload) }
      : {}),
  });
  const data = await response.json().catch(() => null);
  if (!response.ok || !data || data.error) {
    const message = data?.error?.message || data?.error || data?.detail || t("readFailed") + " " + response.status;
    throw Object.assign(new Error(message), {status: response.status});
  }
  return data;
}
function useRun(id) {
  clearRunSetup();
  current = id || "";
  save("run", current);
  const url = new URL(window.location.href);
  if (current) url.searchParams.set("run", current);
  else url.searchParams.delete("run");
  window.history.replaceState(null, "", url);
  selected = null;
  captureChoice = "latest";
  lastView = "";
  generation++;
  $("answer").value = "";
  $("chat").value = "";
  notice("");
  setAlert("");
  paint();
}
function displayStrings() {
  document.documentElement.lang = lang;
  document.querySelectorAll("[data-t]").forEach((n) => {
    n.textContent = t(n.dataset.t);
  });
  for (const row of $("droplet-channels").children) {
    row.querySelector("legend").textContent = t("cyclePump").replace("{n}", row.dataset.channel);
  }
  $("history").setAttribute("aria-label", t("experiments"));
  $("capture-choice").setAttribute("aria-label", t("capture"));
  $("goal").placeholder = t("example");
  $("chat").placeholder = t("message");
  $("language").textContent = lang === "hy" ? "English" : "Հայերեն";
  $("language").lang = lang === "hy" ? "en" : "hy";
  if ($("alerts").dataset.deskMessage) $("alerts").textContent = t($("alerts").dataset.deskMessage);
}
const openDesk = () => runList.find(run => run.status === "desk_open");
function pumpDeskReserved() {
  return lab?.pump?.owner === "instrument desk" || Boolean(openDesk());
}
function canDeleteChat(run) {
  return run.can_delete_chat ?? (["completed", "stopped"].includes(run.status) && !run.ticket && !run.uncertain);
}
const pendingChatKey = (run) => "pendingChat." + run.mode + "." + run.id;
const deleteFromServer = (id) => api("/api/runs/" + encodeURIComponent(id) + "/chat", null, "DELETE");

async function deleteChat(run) {
  if (writing || !connected || !canDeleteChat(run)) return;
  if (!window.confirm(t("confirmDelete").replace("{title}", () => run.goal || run.id))) return;
  generation++;
  lock(true);
  renderSidebar();
  setAlert("");
  try {
    let queued = false;
    try {
      await deleteFromServer(run.id);
    } catch (error) {
      if (serverDeletesChats || ![404, 405].includes(error.status)) throw error;
      // A running hardware session can keep a previous API version alive during an upgrade.
      localStorage.setItem("photonics." + pendingChatKey(run), "1");
      queued = true;
    }
    runList = runList.filter(r => r.id !== run.id);
    if (current === run.id) useRun("");
    notice(t(queued ? "chatQueued" : "chatDeleted"));
  } catch (error) {
    setAlert(error.message);
  } finally {
    lock(false);
    paint();
    const selection = $("history").querySelector('[aria-current="true"]') || $("new");
    selection.focus({preventScroll:true});
    void refresh();
  }
}

async function visibleChats(response) {
  const visible = [];
  let issue;
  for (const run of response.runs) {
    const key = pendingChatKey(run);
    if (!read(key)) {
      visible.push(run);
      continue;
    }
    if (canDeleteChat(run) && (!response.chat_deletion || Date.now() < retryChatDeletesAt)) continue;
    try {
      if (!canDeleteChat(run)) throw new Error(t("finishBeforeDelete"));
      await deleteFromServer(run.id);
    } catch (error) {
      issue = error.message;
      if (canDeleteChat(run) && (!error.status || error.status >= 500 || error.status === 429)) {
        retryChatDeletesAt = Date.now() + 60_000;
        continue;
      }
      visible.push(run);
    }
    localStorage.removeItem("photonics." + key);
  }
  return {visible, issue};
}

function historyRow(r) {
  const title = r.goal || r.id;
  const row = el("div", undefined, "history-row");
  const open = btn(title, async () => {
    if (writing || current === r.id) return;
    useRun(r.id);
    await fetchRun();
  });
  open.title = title + " · " + r.id;
  open.setAttribute("aria-current", String(current === r.id));
  const remove = btn("", () => deleteChat(r));
  remove.className = "delete-chat";
  remove.setAttribute("aria-label", t("deleteChat") + " · " + title);
  remove.disabled = writing || !connected || !canDeleteChat(r);
  remove.title = canDeleteChat(r) ? t("deleteChat") : t(r.status === "desk_open" ? "releaseBeforeDelete" : "finishBeforeDelete");
  const icon = svgEl("svg", {
    viewBox:"0 0 24 24", width:18, height:18, fill:"none", stroke:"currentColor",
    "stroke-width":1.6, "stroke-linecap":"round", "stroke-linejoin":"round", "aria-hidden":"true",
  });
  icon.append(svgEl("path", {d:"M3 6h18 M9 6V4h6v2 M6 6l1 15h10l1-15 M10 10v7 M14 10v7"}));
  remove.append(icon);
  row.dataset.runId = r.id;
  row.append(open, remove);
  return row;
}

function renderSidebar() {
  const pump = lab?.pump;
  const reserved = pumpDeskReserved();
  const channels = connected && pump?.connected && !reserved ? pump.channels || [] : [];
  const menu = $("pump-channel");
  if (menu.dataset.channels !== channels.join(",")) {
    const previous = menu.value;
    menu.replaceChildren(...channels.map((channel) => new Option(String(channel), String(channel))));
    if (channels.includes(Number(previous))) menu.value = previous;
    menu.dataset.channels = channels.join(",");
  }
  const fixed = pump?.modes?.includes("fixed_pulse");
  const pumpDisabled = writing || !channels.length || !pump?.manual_enabled;
  menu.disabled = $("pump-seconds").disabled = pumpDisabled;
  $("pump-power").disabled = $("pump-direction").disabled = pumpDisabled || Boolean(fixed);
  if (fixed) { $("pump-power").value = 100; $("pump-direction").value = 1; }
  $("pump-seconds").min = fixed ? "0.1" : "0.001";
  if (fixed) $("pump-seconds").max = "2"; else $("pump-seconds").removeAttribute("max");
  $("pump-preview").disabled = pumpDisabled;
  const reviewingPump = selected?.protocol === "manual_pump" && !["completed", "stopped"].includes(selected.status);
  show("pump-form", channels.length > 0 && !reviewingPump);
  show("desk-reservation", reserved);
  show("end-instruments", reserved);
  $("end-instruments").textContent = t(endingDesk ? "endingDesk" : "endDesk");
  $("end-instruments").disabled = !connected || !openDesk() || Boolean(endingDesk) || writing;
  $("open-instruments").disabled = !connected || Boolean(endingDesk) || writing;
  $("open-instruments").textContent = t(connected && reserved ? "reopenDesk" : "instrumentControls");
  for (const id of ["make-plan", "four-pump-cycle", "cycle-speed-preview", "droplet-preview", "capture-pair", "rehearsal", "home-preview", "detect-glass", "detect-drops", "fixture"]) {
    $(id).disabled = reserved || !connected || writing;
  }
  $("cycle-speed-cancel").disabled = $("droplet-cancel").disabled = writing;
  const history = $("history");
  const focused = history.contains(document.activeElement) ? document.activeElement : null;
  const items = runList.map(historyRow);
  history.replaceChildren(...(items.length ? items : [el("p", t("noRuns"), "hint")]));
  if (focused) {
    const row = items.find(item => item.dataset.runId === focused.parentElement?.dataset.runId);
    row?.querySelector(focused.classList.contains("delete-chat") ? ".delete-chat" : "[aria-current]")?.focus({preventScroll:true});
  }
  const mode = lab?.mode || selected?.mode;
  show("printer-login", connected && mode === "hardware" && lab?.printer?.windows_login === true);
  $("printer-login").disabled = openingPrinterLogin;
  if (connected && lab?.printer?.connected && $("notice").dataset.t === "printerLoginPending") {
    notice(t("printerLoginConnected"), "printerLoginConnected");
  }
  show("desk-scene-label", connected && !reserved && mode === "simulation");
  show("offline-tools", connected && mode === "simulation");
  $("mode").textContent = !connected ? t(lab ? "offline" : "loading") : human(mode || "unknown");
  $("mode").dataset.kind = mode || "";
  const raw = lab?.capabilities ?? {},
    rows = [];
  // Show only evidence returned by the service. An absent driver is unknown.
  const caps = Array.isArray(raw) ? Object.fromEntries(raw.map((k) => [k, true])) : raw;
  for (const key of ["camera", "printer", "pump", "raman"]) {
    const alias = { pump: "pumps", camera: "cameras" }[key];
    const value = lab?.[key] ?? lab?.[alias] ?? caps?.[key] ?? caps?.[alias];
    const ok =
      typeof value === "boolean"
        ? value
        : typeof value === "object" && value !== null
          ? [value.connected, value.available, value.ready].find((flag) => typeof flag === "boolean")
          : undefined;
    let state = typeof value === "string" ? value : "unknown";
    const telemetry = key === "printer" && value?.telemetry?.available ? value.telemetry : null;
    if (!connected) state = lab ? "offline" : "loading";
    else if (telemetry) state = "telemetryOnly";
    else if (key === "camera" && value?.registered_capture_available === false && value.available?.length) state = "camerasDetected";
    else if (key === "raman" && value?.connected && !value.acquisition_available) state = "spectrometerDetected";
    else if (ok === false) state = "unavailable";
    else if (key === "pump" && reserved) state = "pumpDesk";
    else if (ok === true) state = mode === "simulation" ? "simulated" : "available";
    const row = el("div", undefined, "device"),
      name = el("span");
    name.append(el("i", undefined, "dot"), document.createTextNode(t(key)));
    row.dataset.ok = String(connected && (ok === true || Boolean(telemetry)) && state !== "pumpDesk");
    if (state === "pumpDesk") row.dataset.reserved = "true";
    row.append(name, el("span", human(state)));
    if (value?.reason || value?.error) row.title = value.reason || value.error;
    if (connected && telemetry) {
      const link = el("a", telemetry.pose.join(", ") + " mm");
      link.href = telemetry.url;
      link.target = "_blank";
      link.rel = "noopener noreferrer";
      row.lastElementChild.append(document.createElement("br"), link);
    }
    if (connected && key === "raman" && value?.devices?.length) {
      row.lastElementChild.append(document.createElement("br"), document.createTextNode(
        value.devices.map(device => device.serial).join(", ")
      ));
    }
    if (connected && key === "camera" && value?.registered_capture_available === false && value.available?.length) {
      const names = value.available.map(camera => camera.name).join(", ");
      row.lastElementChild.append(document.createElement("br"), document.createTextNode(names));
    }
    if (connected && key === "pump" && ok !== false && Array.isArray(value?.channels) && value.channels.length) {
      const info = entryDetails(
        t("channels") + " " + value.channels.join(", "),
        spec({ firmware: value.firmware, modes: value.modes }),
      );
      info.className = "pump-details";
      rows.push(row, info);
    } else rows.push(row);
  }
  if (lab?.provider) {
    const row = el("div", undefined, "device");
    row.append(
      el("span", t("provider")),
      el("span", typeof lab.provider === "string" ? lab.provider : lab.provider.name || "—"),
    );
    rows.push(row);
  }
  $("devices").replaceChildren(...rows);
}
const isCycle = plan => ["four_pump_cycle", "custom_cycle"].includes(plan?.purpose);

function cycleStepTitle(step, lastStep) {
  if (step.action === "pump" || step.action === "droplet") {
    return t("cyclePump").replace("{n}", step.channel) + " · " + t(step.action === "droplet" ? "oneDrop" : "timedPulse");
  }
  if (step.action === "move") return t(step.tool === "raman" ? "cycleRaman" : "cycleNozzle");
  if (step.action === "home") return t(lastStep ? "cycleReturn" : "cycleHome");
  return t("registeredPair");
}

function renderPlan(run) {
  const plan = run.plan;
  show("plan-block", Boolean(plan));
  if (!plan) return;
  const manual = plan.purpose === "manual_move";
  $("plan-heading").textContent = t(manual ? "motionPreview" : "plan");
  $("rev").textContent = t("revision") + " " + run.revision;
  const important = ["revision_reason", "expected_xy", "observed_xy", "target_xy"];
  const opened = Boolean($("plan").firstElementChild?.open);
  const content = fields(Object.fromEntries(important.filter((k) => k in plan).map((k) => [k, plan[k]])));
  const nodes = [content];
  if (isCycle(plan) && plan.speeds) nodes.push(fields(plan.speeds));
  if (plan.droplet_settings && Object.keys(plan.droplet_settings).length) {
    const recipes = el("dl", undefined, "key-values");
    for (const [channel, recipe] of Object.entries(plan.droplet_settings)) {
      const row = el("div", undefined, "kv");
      row.append(el("dt", t("cyclePump").replace("{n}", channel)),
        el("dd", recipe.material + " · " + recipe.power_pct + "% · " + recipe.seconds + " s"));
      recipes.append(row);
    }
    nodes.push(el("h3", t("oneDropSettings")), recipes);
  }
  if (manual) {
    if (["raman_absolute", "pump_absolute"].includes(plan.motion?.frame)) {
      const {x, y, z} = plan.motion.axes;
      const label = plan.motion.frame === "pump_absolute"
        ? t("outletDestination").replace("{n}", plan.motion.channel) : t("ramanDestination");
      nodes.push(el("h3", label), el("p", formatPose([x, y, z]), "coordinate"));
    }
    nodes.push(el("p", t("noDispense"), "dose"));
  } else if (plan.purpose === "pump_off_rehearsal") {
    nodes.push(el("p", t("pumpOffRoute"), "dose"));
  } else if (plan.dose) {
    const dose = plan.dose,
      pulse = el("div", undefined, "dose");
    pulse.append(
      el("strong", t(dose.requested_droplets === 1 ? "oneDrop" : "timedPulse")),
      el("span", t("channel") + " " + dose.channel + " · " + dose.power_pct + "% · " + dose.seconds + " s" + (dose.material ? " · " + dose.material : "")),
    );
    nodes.push(pulse);
  }
  const custom = plan.purpose === "custom_cycle";
  const sections = custom ? plan.steps.map((step, i) => {
    const section = el("section");
    section.append(el("h3", (i + 1) + ". " + cycleStepTitle(step, i === plan.steps.length - 1)));
    return section;
  }) : [];
  nodes.push(...sections);
  for (const route of plan.routes || []) {
    const box = el("div", undefined, "motion-leg");
    const dose = route.dose_after_arrival;
    let title = manual ? t("printerCoordinates") : human(route.leg || "path");
    if (custom) {
      title = t(route.action === "lift" ? "cycleLift" : "printerCoordinates");
    } else if (plan.purpose === "four_pump_cycle") {
      if (dose) title = t("channel") + " " + dose.channel;
      if (route.leg.startsWith("lift_")) title = t("cycleLift");
    }
    if (!custom) box.append(el("h3", title));
    if (route.tool_target) box.append(el("p", t("cycleTool") + " · " + formatPose(route.tool_target)));
    if (custom) box.append(el("h4", title));

    const line = el("ol", undefined, "path-list");
    if (Array.isArray(route.start)) line.append(el("li", formatPose(route.start) + " · " + t("start")));
    for (const [i, pos] of (route.waypoints || []).entries()) {
      const speed = route.speeds_mm_s?.[i];
      const end = manual && i === route.waypoints.length - 1 ? " · " + t("end") : "";
      line.append(el("li", formatPose(pos) + end + (numeric(speed) ? " · " + speed + " mm/s" : "")));
    }
    if (!route.waypoints?.length && !Array.isArray(route.start)) {
      if (Array.isArray(route.end)) line.append(el("li", formatPose(route.end)));
      else if (custom) {
        if (route.printer_xy) line.append(el("li", formatPose(route.printer_xy)));
        line.append(el("li", t("cyclePathUnknown")));
      } else line.append(spec(route));
    }
    box.append(line);
    if (dose) box.append(el("p", t("cycleDose") + " " + dose.channel + " · " + dose.power_pct + "% · " + dose.seconds + " s"
      + (dose.material ? " · " + dose.material : "") + " · " + t(dose.requested_droplets === 1 ? "oneDrop" : "timedPulse"), "dose"));
    if (route.capture_after_arrival) box.append(el("p", t("cycleCapture")));
    if (custom) sections[route.step_index].append(box);
    else nodes.push(box);
  }
  const extraKeys = [
    "objective",
    "strategy",
    "delegated",
    "limits",
    "required_capabilities",
    "calibration_revision",
  ];
  if (plan.purpose === "manual_pump") nodes.push(el("p", t("checkOutlet")));
  else if (!manual && !isCycle(plan)) {
    const details = entryDetails(
      t("settings"),
      fields(Object.fromEntries(extraKeys.filter((k) => k in plan).map((k) => [k, plan[k]]))),
    );
    if (run.status === "awaiting_approval") details.open = true;
    nodes.push(details);
  }
  if (run.approved_revision === run.revision && run.status !== "awaiting_approval") {
    const container = el("div");
    container.append(...nodes);
    const summary = entryDetails(t("settings"), container);
    summary.open = opened;
    $("plan").replaceChildren(summary);
  } else $("plan").replaceChildren(...nodes);
  show("approve", run.status === "awaiting_approval");
  $("approve").textContent = isCycle(plan) ? t("cycleApprove") : manual ? t("approveMove") : plan.purpose === "manual_pump" ? t("approvePump") : t("approve") + " " + run.revision;
}
function updateApprovalControls() {
  const manual = selected?.plan?.purpose === "manual_move" && selected.status === "awaiting_approval";
  const hardware = manual && selected.mode === "hardware";
  const enabled = lab?.printer?.motion_enabled;
  const cycle = isCycle(selected?.plan) && selected.status === "awaiting_approval";
  const reasons = cycle ? [...selected.plan.blockers] : [];
  if (hardware) {
    if (selected.plan.preview_blocker === "bed_mesh_active") reasons.push("bedMeshPreview");
    if (!connected || typeof enabled !== "boolean") reasons.push("motionUnknown");
    else if (!enabled) reasons.push("motionLocked");
    else if (selected.plan.motion_enabled !== true && !reasons.length) reasons.push("refreshToMove");
  }
  $("motion-state").textContent = reasons.map(t).join(" ");
  show("motion-state", reasons.length > 0);
  show("refresh-motion", manual || cycle);
  const prepare = hardware && enabled === true && selected.plan.preview_blocker === "bed_mesh_active";
  $("refresh-motion").textContent = t(prepare ? "prepareMotion" : "refreshMotion");
  $("refresh-motion").dataset.action = prepare ? "prepare_motion" : "refresh_motion";
  $("refresh-motion").disabled = writing || !connected || pumpDeskReserved();
  const pumpLocked = selected?.plan?.purpose === "manual_pump" && (
    !lab?.pump?.manual_enabled || !selected.plan.pump_enabled || !lab.pump.connected
  );
  $("approve").disabled = writing || !connected || pumpDeskReserved() || reasons.length > 0 || pumpLocked;
}
function formatPose(p) {
  if (!Array.isArray(p)) return String(p);
  return (
    ["X", "Y", "Z"]
      .slice(0, p.length)
      .map((axis, i) => axis + " " + (numeric(p[i]) ? Number(p[i].toFixed(3)) : p[i] ?? t("unknown")))
      .join("  ") + " mm"
  );
}
function elapsedBounds(obs, run) {
  if (point(obs.elapsed_interval_s)) return obs.elapsed_interval_s;
  if (obs.kind !== "observation" || !numeric(obs.captured_at) || !point(run.deposition_interval)) return null;
  const [lastEmpty, firstDrop] = run.deposition_interval;
  if (obs.captured_at < firstDrop) return null;
  return [Math.max(0, obs.captured_at - firstDrop), Math.max(0, obs.captured_at - lastEmpty)];
}
function elapsedLabel(bounds) {
  if (!point(bounds)) return "—";
  const [lower, upper] = bounds;
  const n = (v) => v.toLocaleString(locale(), { maximumFractionDigits: 2 });
  return (lower === upper ? n(lower) : n(lower) + "–" + n(upper)) + " s";
}
function svgEl(name, attrs = {}) {
  const n = document.createElementNS("http://www.w3.org/2000/svg", name);
  for (const [k, v] of Object.entries(attrs)) n.setAttribute(k, v);
  return n;
}
function chooseSpot(id) {
  selectedSpot = id;
  for (const element of $("evidence").querySelectorAll("[data-spot]")) {
    const active = element.dataset.spot === id;
    element.classList.toggle("selected-spot", active);
    if (element.hasAttribute("aria-pressed")) element.setAttribute("aria-pressed", String(active));
  }
}
function cameraView(obs, index) {
  const figure = el("figure"),
    box = el("div", undefined, "frame");
  const path = artifact(obs.images[index]);
  const caption = (obs.camera_ids || [])[index] || t("perCamera") + " " + (index + 1);
  const img = el("img");
  img.alt = t("perCamera") + " " + (index + 1) + " · " + t(obs.kind || "observation");
  const svg = svgEl("svg", { "aria-hidden": "true" }),
    outline = (obs.glass_pixels || obs.glass_outlines)?.[index],
    target = obs.target_pixels?.[index];
  function overlay() {
    const w = img.naturalWidth,
      h = img.naturalHeight;
    if (!w || !h) return;
    svg.setAttribute("viewBox", "0 0 " + w + " " + h);
    svg.replaceChildren();
    if (Array.isArray(outline) && outline.length >= 3 && outline.every(point))
      svg.append(svgEl("polygon", { points: outline.map((p) => p[0] + "," + p[1]).join(" "), class: "glass" }));
    const r = Math.max(w / 100, 5);
    if (point(target)) {
      const [x, y] = target;
      svg.append(
        svgEl("path", {
          d: "M " + (x - r * 1.4) + " " + y + " h " + r * 2.8 + " M " + x + " " + (y - r * 1.4) + " v " + r * 2.8,
          class: "target",
        }),
      );
    }
    for (const [i, d] of (obs.drops || []).entries()) {
      const p = d.pixels?.[index];
      if (!point(p)) continue;
      const id = obs.capture_id + "/" + (d.id ?? i + 1);
      const circle = svgEl("circle", { cx: p[0], cy: p[1], r,
        class: "spot " + (d.status === "review" ? "review " : "") + (id === selectedSpot ? "selected-spot" : ""),
        "data-spot": id });
      circle.addEventListener("click", () => chooseSpot(id));
      svg.append(circle);
      const text = svgEl("text", { x: p[0] + r, y: p[1] - r, "font-size": Math.max(12, w * 0.018) });
      text.textContent = String(d.id ?? i + 1);
      svg.append(text);
    }
  }
  if (path) {
    const link = el("a");
    link.href = path;
    link.target = "_blank";
    link.rel = "noopener";
    link.title = t("original");
    img.addEventListener("load", overlay);
    img.src = path;
    link.append(img);
    box.append(link, svg);
  } else box.append(el("span", t("unavailable")));
  figure.append(
    box,
    el("figcaption", String(caption) + " · " + timestamp(obs.frame_times?.[index] ?? obs.captured_at)),
  );
  return figure;
}
function renderEvidence(run) {
  const observations = [...(run.observations || [])];
  if (!observations.length && run.plan?.reference_images?.length)
    observations.push({ kind: "previewFrame", mode: run.mode, images: run.plan.reference_images });
  const available = observations
    .map((o, i) => ({ o, i }))
    .filter(({ o }) => Array.isArray(o.images) && o.images.length > 0);
  show("evidence-block", available.length > 0);
  if (!available.length) return;
  const menu = $("capture-choice"),
    options = [el("option", t("latest"))];
  options[0].value = "latest";
  for (const { o, i } of available.slice().reverse()) {
    const opt = el("option", t(o.kind || "observation") + " · " + timestamp(o.captured_at));
    opt.value = String(i);
    options.push(opt);
  }
  menu.replaceChildren(...options);
  if (!options.some((n) => n.value === captureChoice)) captureChoice = "latest";
  menu.value = captureChoice;
  const obs = captureChoice === "latest" ? available.at(-1).o : observations[Number(captureChoice)];
  const pair = el("div", undefined, "pair");
  obs.images.slice(0, 2).forEach((p, i) => pair.append(cameraView(obs, i)));
  const legend = el("div", undefined, "legend");
  if (obs.target_pixels?.some(point)) legend.append(el("b", t("plannedMarker")));
  if (obs.drops?.some((d) => d.pixels?.some(point))) legend.append(el("strong", t("observedMarker")));
  if (obs.quality) legend.append(el("span", t("quality") + " · " + human(obs.quality)));
  const elapsed = elapsedBounds(obs, run);
  if (elapsed) legend.append(el("span", t("elapsed") + " · " + elapsedLabel(elapsed)));
  if (obs.mode) legend.append(el("span", t("mode") + " · " + human(obs.mode)));
  const nodes = [pair, legend];
  if (point(obs.slide_center_xy)) nodes.push(el("p", t("glassCenter") + " · " + xy(obs.slide_center_xy) + " mm"));
  if (obs.drops?.length) {
    const wrap = el("div", undefined, "table-wrap"),
      table = el("table"),
      head = el("tr"),
      thead = el("thead"),
      body = el("tbody");
    for (const k of ["drop", "match", "center", "ramanXY", "footprint"]) head.append(el("th", t(k)));
    thead.append(head);
    table.append(thead, body);
    obs.drops.forEach((d, i) => {
      const tr = el("tr");
      const number = d.id ?? i + 1;
      const id = obs.capture_id + "/" + number;
      const cell = el("td");
      const select = btn("#" + number + (d.color ? " · " + human(d.color) : ""), () => chooseSpot(id));
      select.dataset.spot = tr.dataset.spot = id;
      select.setAttribute("aria-pressed", String(id === selectedSpot));
      tr.classList.toggle("selected-spot", id === selectedSpot);
      cell.append(select);
      tr.append(cell);
      for (const v of [
        [human(d.status || "unknown"), d.review_reason && human(d.review_reason)].filter(Boolean).join(" · "),
        xy(d.center_xy),
        xy(d.raman_xy_mm),
        numeric(d.area_mm2) ? d.area_mm2.toFixed(2) : "—",
      ])
        tr.append(el("td", v));
      body.append(tr);
    });
    wrap.append(table);
    nodes.push(wrap);
  } else if (!obs.glass_only && obs.quality === "ok" && obs.kind !== "previewFrame")
    nodes.push(el("p", obs.kind === "reference" ? t("referenceOnly") : t("noDrops"), "hint"));
  if (obs.uncertainty || obs.reason) nodes.push(spec(obs.uncertainty || obs.reason));
  $("evidence").replaceChildren(...nodes);
}
function renderReport(run) {
  show("report-block", Boolean(run.report));
  if (!run.report) return;
  const result = typeof run.report === "object" ? { ...run.report } : run.report;
  if (Array.isArray(result.deposition_interval))
    result.deposition_interval = result.deposition_interval.map(timestamp).join(" – ");
  const resultArtifact = artifact(result.artifact);
  if (typeof result === "object") {
    delete result.artifact;
    delete result.series;
  }
  const nodes = [spec(result)];
  if (resultArtifact) {
    const filename = resultArtifact.split("/").at(-1);
    const a = el(
      "a",
      t(run.stage === "fixture" || filename === "synthetic-spectrum.csv" ? "csv" : "footprintCsv"),
      "artifact-link",
    );
    a.href = resultArtifact;
    a.download = decodeURIComponent(filename);
    nodes.push(a);
  }
  const series = (run.observations || []).filter((o) => numeric(o.footprint_mm2) && numeric(o.captured_at));
  if (series.length > 1) {
    const wrap = el("div", undefined, "table-wrap"),
      table = el("table"),
      head = el("tr");
    head.append(el("th", t("captureTime")), el("th", t("elapsed")), el("th", t("footprint")));
    table.append(head);
    for (const o of series) {
      const row = el("tr");
      row.append(
        el("td", timestamp(o.captured_at)),
        el("td", elapsedLabel(elapsedBounds(o, run))),
        el("td", o.footprint_mm2.toFixed(2)),
      );
      table.append(row);
    }
    wrap.append(table);
    nodes.push(entryDetails(t("footprintSeries"), wrap));
  }
  $("report").replaceChildren(...nodes);
}
function renderJournal(run) {
  const events = run.events || [];
  const open = new Set([...$("timeline").querySelectorAll("details[open]")].map((n) => n.dataset.event));
  $("event-count").textContent = String(events.length);
  const list = [];
  for (let i = events.length - 1; i >= 0; i--) {
    const event = events[i],
      item = el("li"),
      header = el("div"),
      val = event.detail;
    const action = human(event.kind === "approve" ? "approveEvent" : event.kind || "");
    const stage = val?.stage && human(val.stage);
    header.append(el("strong", stage ? stage + " · " + action : action), el("time", timestamp(event.at)));
    item.append(header);
    const reason = val?.error || val?.result?.reason || val?.result?.note;
    if (reason) item.append(el("p", reason, "hint"));
    if (val && typeof val === "object" && Object.keys(val).length) {
      const detail = entryDetails(t("details"), spec(val));
      detail.open = open.has(String(i));
      detail.dataset.event = String(i);
      item.append(detail);
    } else if (typeof val === "string" && val) item.append(el("p", val, "hint"));
    list.push(item);
  }
  if (!list.length) list.push(el("li", t("noEvents"), "hint"));
  $("timeline").replaceChildren(...list);
}
function paint() {
  displayStrings();
  renderSidebar();
  const run = selected;
  show("composer", !current);
  show("run", Boolean(run));
  $("new").setAttribute("aria-current", String(!current));
  $("page-title").textContent = run?.goal || (current ? t("loading") : t("new"));
  $("run-meta").textContent = run
    ? t("run") + " · " + run.id + " · " + human(run.mode || lab?.mode || "unknown")
    : "";
  $("controls").replaceChildren();
  if (!run) return;
  for (const name of ["pause", "resume", "stop"]) {
    const active =
      name === "pause"
        ? ["planning", "running"].includes(run.status)
        : name === "resume"
          ? ["blocked", "paused"].includes(run.status) && !run.uncertain && !run.ticket
          : !["completed", "stopped"].includes(run.status) && !run.uncertain;
    if (active) {
      if (run.status === "desk_open") continue;
      const b = btn(t(name), () => perform(name));
      b.disabled = writing;
      $("controls").append(b);
    }
  }
  if (
    ["running", "paused"].includes(run.status) &&
    !run.ticket &&
    run.observed_xy &&
    ["observe", "interpret"].includes(run.stage)
  ) {
    const b = btn(t("inspectRoute"), () => perform("retarget"));
    b.disabled = writing;
    $("controls").append(b);
  }
  const state = el("span", t(run.status), "chip");
  state.dataset.kind = ["awaiting_approval", "question", "blocked"].includes(run.status) ? "review" : "";
  $("state-line").replaceChildren(state);
  if (run.next_due != null && run.status === "running")
    $("state-line").append(el("span", t("nextDue") + " · " + timestamp(run.next_due), "hint"));
  if (run.error || run.blocked_reason) $("state-line").append(el("span", String(run.error || run.blocked_reason)));
  show("question-block", Boolean(run.question) && ["blocked", "question"].includes(run.status));
  $("question-text").textContent = typeof run.question === "string" ? run.question : run.question?.text || "";
  const reconcile = run.status === "blocked" && Boolean(run.uncertain);
  show("answer-form", run.status === "question" || (reconcile && !run.ticket));
  $("answer").placeholder = t(reconcile ? "inspection" : "answer");
  $("answer-form").querySelector("button").textContent = t(reconcile ? "reconcile" : "sendAnswer");
  const sig = JSON.stringify([lang, run, captureChoice]);
  if (lastView !== sig) {
    renderPlan(run);
    renderEvidence(run);
    renderReport(run);
    renderJournal(run);
    lastView = sig;
  }
  updateApprovalControls();
  const log = $("conversation");
  log.replaceChildren();
  for (const event of run.events || []) {
    if (event.kind !== "conversation") continue;
    for (const speaker of ["operator", "assistant"]) {
      const message = event.detail?.[speaker];
      if (!message) continue;
      const p = el("p", undefined, "chat-msg");
      p.append(el("strong", t(speaker) + " · "), document.createTextNode(String(message)));
      log.append(p);
    }
  }
}
function update(run) {
  if (!run || !run.id) return;
  if (run.id === current) selected = run;
  if (!runList.some((r) => r.id === run.id)) runList.unshift(run);
  else runList = runList.map((r) => (r.id === run.id ? run : r));
}
async function fetchRun() {
  const id = current,
    gen = generation;
  if (!id) return;
  try {
    const r = await api("/api/runs/" + encodeURIComponent(id));
    if (gen !== generation || id !== current) return;
    update(r.run || r);
    paint();
  } catch (e) {
    if (gen === generation) setAlert(e.message);
  }
}
async function refresh(forceStatus = false) {
  if (polling || writing) {
    if (forceStatus) refreshAfterPoll = true;
    return;
  }
  forceStatus = forceStatus || refreshAfterPoll;
  refreshAfterPoll = false;
  polling = true;
  const gen = generation,
    id = current,
    refreshStatus = forceStatus || !lab || !connected || Date.now() - statusCheckedAt > 20000;
  try {
    const [state, runs, detail] = await Promise.all([
      refreshStatus ? api("/api/status") : lab,
      api("/api/runs"),
      id ? api("/api/runs/" + encodeURIComponent(id)).catch(() => null) : null,
    ]);
    if (gen !== generation || writing) return;
    const previousDesk = openDesk()?.id;
    const history = await visibleChats(runs);
    if (gen !== generation || writing) return;
    if (refreshStatus) statusCheckedAt = Date.now();
    lab = state;
    serverDeletesChats = runs.chat_deletion === true;
    runList = history.visible;
    if (endingDesk && openDesk()?.id !== endingDesk) endingDesk = "";
    if (previousDesk !== openDesk()?.id && !refreshStatus) refreshAfterPoll = true;
    if (!pumpDeskReserved() && $("alerts").dataset.deskMessage) setAlert("");
    if (!connected) setAlert("");
    connected = true;
    if (id) {
      if (!runList.some((r) => r.id === id)) useRun("");
      else if (detail) update(detail.run || detail);
      else setAlert(t("refreshFailed"));
    }
    if (history.issue) setAlert(history.issue);
    paint();
  } catch (e) {
    if (gen === generation) {
      connected = false;
      setAlert(t("unreachable") + " " + e.message);
      renderSidebar();
      updateApprovalControls();
    }
  } finally {
    polling = false;
    if (refreshAfterPoll && !writing) void refresh(true);
  }
}
function lock(on) {
  writing = on;
  for (const n of document.querySelectorAll(
    "#composer button,#approve,#controls button,#answer-form button,#chat-form button,#new",
  ))
    n.disabled = on;
  renderSidebar();
  updateApprovalControls();
}
async function perform(action, extra = {}, continuingSetup = false) {
  const instant = action === "all_off";
  if (writing && !instant) return;
  if (!instant && !continuingSetup) clearRunSetup();
  if (pumpDeskReserved() && ["create", "four_pump_cycle", "capture_pair", "rehearsal", "detect_glass", "detect_drops", "manual_pump", "spectral_fixture", "prepare_motion", "refresh_motion", "approve"].includes(action)) {
    setAlert(t("deskReservation"));
    return;
  }
  const startingId = current,
    rev = selected?.revision;
  if (!instant) {
    generation++;
    lock(true);
  } else $("off").disabled = true;
  setAlert("");
  notice(t("pending"));
  try {
    const data = await api("/api/action", {
      action,
      language: lang,
      ...(startingId ? { run_id: startingId } : {}),
      ...(["approve", "prepare_motion"].includes(action) ? { revision: rev } : {}),
      ...extra,
    });
    if (data.speeds_required || data.droplet_settings_required) {
      notice("");
      pendingSetup = {action, extra};
      if (data.speeds_required) openCycleSpeedPrompt();
      else openDropletPrompt(data.channels);
      return;
    }
    if (data.instrument_path) {
      save("run", data.run_id);
      localStorage.setItem("labLanguage", lang);
      location.assign(data.instrument_path);
      return;
    }
    if (instant) {
      const reply = data.device,
        parts = [reply?.acknowledged ? t("offAck") : data.message || t("settled")];
      if (reply?.mode) parts.push(human(reply.mode));
      if (reply?.output_state) parts.push(reply.output_state);
      notice(parts.join(" · "));
      return;
    }
    if (data.run?.id && startingId !== data.run.id) {
      useRun(data.run.id);
      $("goal").value = "";
    }
    if (continuingSetup) clearRunSetup();
    if (data.run) update(data.run);
    if (action === "refresh_motion") statusCheckedAt = 0;
    if (action === "chat") {
      $("chat").value = "";
      notice(data.run ? "" : data.message || "");
    } else {
      notice(data.message || "");
      if (action === "answer" || action === "reconcile") $("answer").value = "";
    }
    paint();
  } catch (e) {
    notice("");
    setAlert(e.message);
  } finally {
    if (instant) $("off").disabled = false;
    else lock(false);
    void refresh();
  }
}
$("language").addEventListener("click", () => {
  lang = lang === "en" ? "hy" : "en";
  save("lang", lang);
  lastView = "";
  paint();
});
$("new").addEventListener("click", () => {
  useRun("");
  $("goal").focus();
});
for (const [button, example] of [["example", "example"], ["move-example", "moveExample"]]) {
  $(button).addEventListener("click", () => {
    $("goal").value = t(example);
    $("goal").focus();
  });
}
$("refresh-motion").addEventListener("click", (event) => perform(event.currentTarget.dataset.action));
$("printer-login").addEventListener("click", async () => {
  if (openingPrinterLogin || !connected || lab?.mode !== "hardware" || !lab.printer?.windows_login) return;
  openingPrinterLogin = true;
  $("printer-login").disabled = true;
  setAlert("");
  try {
    await api("/api/printer/login", null, "POST");
    notice(t("printerLoginPending"), "printerLoginPending");
  } catch (error) {
    setAlert(error.message);
  } finally {
    openingPrinterLogin = false;
    renderSidebar();
    void refresh(true);
  }
});
for (const [id, action] of [["detect-glass", "detect_glass"], ["detect-drops", "detect_drops"]]) {
  $(id).addEventListener("click", () => {
    const rows = selected?.observations || [];
    const pair = captureChoice === "latest" ? rows.at(-1) : rows[Number(captureChoice)];
    perform(action, pair?.capture_id ? {capture_id: pair.capture_id} : {});
  });
}
$("home-preview").addEventListener("click", () => perform("create", {goal: lang === "hy" ? "Գնա տուն" : "Move home"}));
$("open-instruments").addEventListener("click", async () => {
  try {
    const desk = openDesk();
    const result = desk
      ? {run_id: desk.id, path: "/instruments/" + encodeURIComponent(desk.id) + "/"}
      : await api("/api/instruments/open", {language:lang, scene:lab?.mode === "simulation" ? $("desk-scene").value : "original"});
    save("run", result.run_id);
    localStorage.setItem("labLanguage", lang);
    location.assign(result.path);
  } catch (error) { setAlert(error.message); }
});
$("end-instruments").addEventListener("click", async () => {
  const id = openDesk()?.id;
  if (!id || !connected || endingDesk || writing) return;
  endingDesk = id;
  setAlert("");
  notice("");
  renderSidebar();
  try {
    const result = await api("/instruments/" + encodeURIComponent(id) + "/end", null, "POST");
    if (result.closed !== true) throw new Error(t("deskEndUnconfirmed"));
    save("endedInstrumentSession", id);
    notice(t("endedDesk"));
    generation++;
  } catch (error) {
    endingDesk = "";
    setAlert(error.message);
  } finally {
    renderSidebar();
    void refresh(true);
  }
});
$("pump-form").addEventListener("submit", (event) => {
  event.preventDefault();
  if ($("pump-preview").disabled) return;
  perform("manual_pump", {channel: Number($("pump-channel").value),
    power_pct: Number($("pump-power").value) * Number($("pump-direction").value),
    seconds: Number($("pump-seconds").value)});
});
$("capture-pair").addEventListener("click", () => perform("capture_pair"));
function clearRunSetup() {
  pendingSetup = null;
  show("cycle-speed-prompt", false);
  show("droplet-prompt", false);
  $("droplet-channels").replaceChildren();
  $("cycle-speed-form").reset();
}
function openCycleSpeedPrompt() {
  $("cycle-speed-form").reset();
  for (const input of $("cycle-speed-form").querySelectorAll("input")) input.setCustomValidity("");
  show("cycle-speed-prompt", true);
  show("droplet-prompt", false);
  $("cycle-xy-speed").focus();
}
$("four-pump-cycle").addEventListener("click", () => {
  clearRunSetup();
  pendingSetup = {action: "four_pump_cycle", extra: {}};
  openCycleSpeedPrompt();
});
function cancelSetup() {
  clearRunSetup();
  (current ? $("chat") : $("four-pump-cycle")).focus();
}
$("cycle-speed-cancel").addEventListener("click", cancelSetup);
$("droplet-cancel").addEventListener("click", cancelSetup);
function submitSetup(values) {
  if (pendingSetup) void perform(pendingSetup.action, {...pendingSetup.extra, ...values}, true);
}
$("cycle-speed-form").addEventListener("input", e => e.target.setCustomValidity(""));
$("cycle-speed-form").addEventListener("submit", e => {
  e.preventDefault();
  for (const input of e.currentTarget.querySelectorAll("input")) {
    if (!(input.valueAsNumber > 0)) {
      input.setCustomValidity(t("positiveSpeed"));
      input.reportValidity();
      return;
    }
  }
  submitSetup({speeds: {
    xy_mm_s: $("cycle-xy-speed").valueAsNumber,
    z_mm_s: $("cycle-z-speed").valueAsNumber,
  }});
});
function openDropletPrompt(channels) {
  const rows = channels.map(channel => {
    const row = $("droplet-pump-fields").content.firstElementChild.cloneNode(true);
    row.dataset.channel = channel;
    return row;
  });
  $("droplet-channels").replaceChildren(...rows);
  show("cycle-speed-prompt", false);
  show("droplet-prompt", true);
  displayStrings();
  rows[0]?.querySelector("input").focus();
}
$("droplet-form").addEventListener("input", e => e.target.setCustomValidity(""));
$("droplet-form").addEventListener("submit", e => {
  e.preventDefault();
  const recipes = {...pendingSetup?.extra.droplet_settings};
  for (const row of $("droplet-channels").children) {
    const material = row.elements.material;
    if (!material.value.trim()) {
      material.setCustomValidity(t("materialRequired"));
      material.reportValidity();
      return;
    }
    const duration = row.elements.seconds;
    if (!(duration.valueAsNumber > 0)) {
      duration.setCustomValidity(t("positiveDuration"));
      duration.reportValidity();
      return;
    }
    recipes[row.dataset.channel] = {material: material.value.trim(), power_pct: row.elements.power_pct.valueAsNumber,
      seconds: duration.valueAsNumber};
  }
  submitSetup({droplet_settings: recipes});
});
$("rehearsal").addEventListener("click", () => perform("rehearsal"));
$("fixture").addEventListener("click", () => perform("spectral_fixture"));
$("off").addEventListener("click", () => perform("all_off"));
$("create-form").addEventListener("submit", (e) => {
  e.preventDefault();
  const goal = $("goal").value.trim();
  if (goal) void perform("create", { goal });
});
$("approve").addEventListener("click", () => {
  if (selected?.status === "awaiting_approval") void perform("approve");
});
$("answer-form").addEventListener("submit", (e) => {
  e.preventDefault();
  const answer = $("answer").value.trim();
  if (answer) void perform(selected?.uncertain ? "reconcile" : "answer", { answer });
});
$("chat-form").addEventListener("submit", (e) => {
  e.preventDefault();
  const message = $("chat").value.trim();
  if (message) void perform("chat", { message });
});
$("capture-choice").addEventListener("change", () => {
  captureChoice = $("capture-choice").value;
  renderEvidence(selected);
});
window.addEventListener("storage", (event) => {
  if (event.key === "photonics.endedInstrumentSession" && openDesk()?.id === event.newValue) void refresh(true);
});
paint();
void refresh();
setInterval(refresh, 2500);
