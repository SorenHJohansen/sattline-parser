"Syntax version 2.23, date: 2026-06-19-12:00:00.000 N"
"Original file date: ---"
"Program date: 2026-06-19-12:00:00.000, name: SemanticFactsProbe"

BasePicture Invocation
   ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0
    ) : MODULEDEFINITION DateCode_ 1

TYPEDEFINITIONS
   LayoutA = RECORD DateCode_ 1
      X: integer;
      Y: real;
   ENDDEF (*LayoutA*);
   LayoutB = RECORD DateCode_ 2
      RenamedX: integer;
      RenamedY: real;
   ENDDEF (*LayoutB*);
   LayoutC = RECORD DateCode_ 3
      Only: integer;
   ENDDEF (*LayoutC*);
   LayoutD = RECORD DateCode_ 4
      Y: real;
      X: integer;
   ENDDEF (*LayoutD*);
   LayoutE = RECORD DateCode_ 5
      Y: real;
      X: real;
   ENDDEF (*LayoutE*);
   KeyRec = RECORD DateCode_ 6
      Key: integer;
      Other: integer;
   ENDDEF (*KeyRec*);
   ReorderA = RECORD DateCode_ 7
      First: integer;
      Second: integer;
   ENDDEF (*ReorderA*);
   ReorderB = RECORD DateCode_ 8
      Second: integer;
      First: integer;
   ENDDEF (*ReorderB*);

LOCALVARIABLES
   DestA: LayoutA;
   DestB: LayoutB;
   DestC: LayoutC;
   DestD: LayoutD;
   DestE: LayoutE;
   OutRec: KeyRec;
   EnableKey: KeyRec;
   ReorderA: ReorderA;
   ReorderB: ReorderB;
   Jch: JChannelType;
   JournalOp: AsyncOperation;
   Status: integer := 0;
   TimeVal: Time;
   TagIndex: integer := -1;
   ZeroIndex: integer := 0;
   PositiveIndex: integer := 5;
   BelowIndex: integer := -2;
   LongTag: string := "ABCDEFGHIJKLMNOPQRSTUVWXYZ1234567";
   EventObj: tObject;
   EventObj2: tObject;
   EventState: integer := 9;
   EventStateValid: integer := 4;
   EventTime: Time;
   Monitored: boolean := False;
   OldMonitored: boolean := False;
   EventText: string := "";
   EventQueue: tObject;
   NextEvent: EventQueueItem;
   OverFlow: boolean := False;

SUBMODULES
   Worker Invocation
      ( 0.0 , 0.0 , 0.0 , 0.5 , 0.5
       ) : MODULEDEFINITION DateCode_ 7
   MODULEPARAMETERS
      Dest: KeyRec;
      Key: integer;
   LOCALVARIABLES
      WorkerJch: JChannelType;
      WorkerTime: Time;
      WorkerEnable: KeyRec;
      WorkerStatus: integer := 0;
   ModuleDef
   ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )
   ModuleCode
   EQUATIONBLOCK WorkerCode COORD 0.0, 0.0 OBJSIZE 1.0, 1.0 :
      ReadJournalEntryFilt(WorkerJch, "FilteredTag", WorkerTime, Dest, Key, WorkerEnable, True, WorkerStatus);
   ENDDEF (*Worker*) (Dest => OutRec, Key => OutRec.Key, WorkerJch => Jch, WorkerTime => TimeVal, WorkerEnable => EnableKey, WorkerStatus => Status);

ModuleDef
ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )
InteractObjects :
   ComButProc_ ( -0.8 , 0.3 ) ( 0.8 , 0.1 )
      ToggleWindow
      Event_Text_ = "ready"
      Event_Tag_ = "tag"
      Event_Severity_ = 5
      Event_Class_ = 2

   ComButProc_ ( -0.8 , 0.1 ) ( 0.8 , -0.1 )
      ToggleWindow
      Event_Text_ = "partial"

   ComButProc_ ( -0.8 , -0.1 ) ( 0.8 , -0.3 )
      ToggleWindow
      Visible_

ModuleCode
   EQUATIONBLOCK Main COORD 0.0, 0.0 OBJSIZE 1.0, 1.0 :
      OpenJournalChannel(Jch, "Node", "Journal", True, Status);
      WriteJouSingleEntry("Node", "Journal", "SingleTag", TimeVal, DestA, JournalOp, Status);
      WriteJournalEntry(Jch, "LayoutTag", TimeVal, DestA, TagIndex, Status);
      ReadNextJournalEntry(Jch, "LayoutTag", TimeVal, DestB, True, Status);
      WriteJournalEntry(Jch, "LayoutTag2", TimeVal, DestA, TagIndex, Status);
      ReadNextJournalEntry(Jch, "LayoutTag2", TimeVal, DestD, True, Status);
      WriteJournalEntry(Jch, "LayoutTag3", TimeVal, DestA, TagIndex, Status);
      ReadNextJournalEntry(Jch, "LayoutTag3", TimeVal, DestC, True, Status);
      WriteJournalEntry(Jch, "LayoutTag4", TimeVal, DestA, TagIndex, Status);
      ReadNextJournalEntry(Jch, "LayoutTag4", TimeVal, DestE, True, Status);
      WriteJournalEntry(Jch, "ReorderTag", TimeVal, ReorderA, TagIndex, Status);
      ReadNextJournalEntry(Jch, "ReorderTag", TimeVal, ReorderB, True, Status);
      WriteJournalEntry(Jch, LongTag, TimeVal, DestA, TagIndex, Status);
      WriteJournalEntry(Jch, "Dictionary", TimeVal, EventText, TagIndex, Status);
      ReadNextJournalEntry(Jch, "Dictionary", TimeVal, EventText, True, Status);
      ReadNextJournalEntry(Jch, "Dictionary", TimeVal, DestA, True, Status);
      WriteJournalEntry(Jch, "ZeroTag", TimeVal, DestA, ZeroIndex, Status);
      WriteJournalEntry(Jch, "PositiveTag", TimeVal, DestA, PositiveIndex, Status);
      WriteJournalEntry(Jch, "BelowTag", TimeVal, DestA, BelowIndex, Status);
      ReadJournalEntryFilt(Jch, "FilteredOutside", TimeVal, DestA, OutRec.Key, EnableKey, True, Status);
      CloseJournalChannel(Jch, Status);
      DefineEventCondition(EventObj, "_Event_1", EventState, 0, 200, EventText, 1, 7200, 1, EventTime, Monitored, OldMonitored, Status);
      DefineEventCondition(EventObj2, "_Event_1", EventState, 1, 10, EventText, 1, 5000, 7, EventTime, Monitored, OldMonitored, Status);
      DefineEventCondition(EventObj2, "_event_1", EventStateValid, 2, 127, EventText, 1, 0, 3, EventTime, Monitored, OldMonitored, Status);
      TriggerEvent("$Bad", 1, 10, EventText, 1, 1, EventTime, 1, True, Status);
      TriggerEvent("ABCDEFGHIJKLMNOPQRSTUVWXYZ12345", 1, 10, EventText, 1, 1, EventTime, 1, True, Status);
      TriggerEvent("_Event_1", 1, 200, EventText, 1, 1, EventTime, 1, True, Status);
      TriggerEvent("_Event_1", 1, 10, EventText, 1, 2, EventTime, 2, True, Status);
      TriggerEvent("_Event_1", 1, 10, EventText, 1, 3, EventTime, 3, True, Status);
      TriggerEvent("_Event_1", 1, 10, EventText, 1, 4, EventTime, 1, True, Status);
      TriggerEvent("_Event_1", 1, 10, EventText, 1, 1, EventTime, 9, True, Status);
      EventConditionChange(EventObj, Status);
      ResetEventDelay(EventObj, Status);
      GetFirstEventMgrQue(EventQueue, NextEvent, OverFlow, Status);

ENDDEF (*BasePicture*);
